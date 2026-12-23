"""LeakTrace on AWS Lambda: lock an exam paper to a time, open it only in the hall, trace a leaked photo."""
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import boto3
import cv2
import numpy as np
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

import leaktrace as L

HERE = Path(__file__).parent
TYPES = {"/": ("index.html", "text/html; charset=utf-8"), "/app.js": ("app.js", "text/javascript"), "/sample.jpg": ("sample.jpg", "image/jpeg")}
GENESIS, PERIOD = 1692803367, 3          # drand quicknet: one key every 3 seconds
SAMPLE = {"id": "sample", "release": "2026-12-22T00:00:00+00:00", "centres": []}
DAILY_LIMIT = 100                        # new papers per day, so a stranger cannot use up the credits


class Refused(Exception):
    def __init__(self, status, message):
        self.status, self.message = status, message


def table():
    return boto3.resource("dynamodb").Table(os.environ["TABLE"])


def s3():
    return boto3.client("s3")


def read(key):
    return s3().get_object(Bucket=os.environ["BUCKET"], Key=key)["Body"].read()


def tlock(job):
    run = subprocess.run(["node", str(HERE / "lock.mjs")], input=json.dumps(job), capture_output=True, text=True, timeout=25)
    if run.returncode:
        raise RuntimeError(run.stderr[-800:])
    return json.loads(run.stdout)


def b64(data):
    return base64.b64encode(data).decode()


def now():
    return datetime.now(timezone.utc)


def is_taken(error):
    return error.response["Error"]["Code"] == "ConditionalCheckFailedException"


# ---- custody log: each entry's hash covers the previous one, so an edit breaks every entry after it ----

def log(exam):
    rows, page = [], {}
    while True:
        r = table().query(KeyConditionExpression=Key("pk").eq(exam + "#log"), ConsistentRead=True, **page)
        rows += r["Items"]
        if "LastEvaluatedKey" not in r:
            return [{k: row[k] for k in ("body", "prev", "hash")} for row in rows]
        page = {"ExclusiveStartKey": r["LastEvaluatedKey"]}


def record(exam, event, **details):
    body = json.dumps({"at": now().isoformat(timespec="seconds"), "event": event, **details})
    for _ in range(5):                   # two events at once: the loser retries on the next number
        rows = log(exam)
        prev = rows[-1]["hash"] if rows else ""
        try:
            table().put_item(Item={"pk": exam + "#log", "sk": f"{len(rows):06d}", "body": body, "prev": prev,
                                   "hash": hashlib.sha256(f"{prev}\n{body}".encode()).hexdigest()},
                             ConditionExpression="attribute_not_exists(pk)")
            return
        except ClientError as e:
            if not is_taken(e):
                raise
    raise Refused(503, "The custody log is busy. Please try again.")


# ---- exams ----

def exams():
    items = table().query(KeyConditionExpression=Key("pk").eq("exams"), ScanIndexForward=False, Limit=DAILY_LIMIT)["Items"]
    return [{"id": i["sk"], "release": i["release"], "round": int(i["round"]), "centres": [int(c) for c in i["centres"]]} for i in items]


def find(exam_id):
    if re.fullmatch(r"\d{14}-[0-9a-f]{6}", exam_id or ""):
        items = table().query(KeyConditionExpression=Key("pk").eq("exams") & Key("sk").eq(exam_id))["Items"]
        if items:
            i = items[0]
            return {"id": i["sk"], "release": i["release"], "round": int(i["round"]), "centres": [int(c) for c in i["centres"]]}
    raise Refused(404, "That paper does not exist.")


def released(exam):
    return now() >= datetime.fromisoformat(exam["release"])


def centre_of(exam, value):
    if value not in exam["centres"]:
        raise Refused(400, "That centre is not in this exam.")
    return value


def create(data):
    minutes = data.get("minutes")
    if type(minutes) is not int or not 1 <= minutes <= 1440:
        raise Refused(400, "Choose between 1 minute and 24 hours.")
    if sum(e["id"][:8] == now().strftime("%Y%m%d") for e in exams()) >= DAILY_LIMIT:
        raise Refused(429, "Today's limit for new demo papers is reached. Please try again tomorrow.")
    seconds = -(-((now() + timedelta(minutes=minutes)).timestamp() - GENESIS) // PERIOD)
    release = datetime.fromtimestamp(GENESIS + seconds * PERIOD, timezone.utc).isoformat()
    exam = {"id": now().strftime("%Y%m%d%H%M%S-") + secrets.token_hex(3), "release": release, "round": int(seconds) + 1,
            "centres": sorted(secrets.SystemRandom().sample(range(1, L.CENTRES), 4))}
    # The paper and the marking secret exist only in memory here. Everything stored is already locked.
    paper = {"secret": secrets.token_hex(16), "words": L.layout(secrets.token_hex(16))}
    halls = {c: {"key": b64(secrets.token_bytes(32)), "code": secrets.token_hex(4)} for c in exam["centres"]}
    jobs = [{"data": b64(json.dumps(paper).encode())}]
    for c in exam["centres"]:
        page = L.render(paper["words"], f"{paper['secret']}/{c}")
        jobs.append({"data": b64(cv2.imencode(".png", page)[1].tobytes()), "hallKey": halls[c]["key"]})
    locked = tlock({"lock": jobs, "round": exam["round"]})
    prints = {}
    for name, text in zip(["paper", *exam["centres"]], locked):
        s3().put_object(Bucket=os.environ["BUCKET"], Key=f"exams/{exam['id']}/{name}.tle", Body=text.encode())
        prints[str(name)] = hashlib.sha256(text.encode()).hexdigest()
    for c, hall in halls.items():
        table().put_item(Item={"pk": exam["id"] + "#hall", "sk": str(c), **hall})
    record(exam["id"], "paper locked", release=release, round=exam["round"], sha256=prints)
    table().put_item(Item={"pk": "exams", "sk": exam["id"], "release": release, "round": exam["round"], "centres": exam["centres"]})
    return {**exam, "codes": {str(c): h["code"] for c, h in halls.items()}}


def pair(exam, data):
    centre = centre_of(exam, data.get("centre"))
    rows = table().query(KeyConditionExpression=Key("pk").eq(exam["id"] + "#hall") & Key("sk").begins_with(str(centre)))["Items"]
    hall = next(r for r in rows if r["sk"] == str(centre))
    if not hmac.compare_digest(str(data.get("code", "")).strip().lower().encode(), hall["code"].encode()):
        raise Refused(403, "That pairing code is wrong.")
    try:
        wrapped = tlock({"wrap": hall["key"], "to": str(data.get("publicKey", ""))})
    except RuntimeError:
        raise Refused(400, "This browser sent an unusable device key.")
    try:
        table().put_item(Item={"pk": exam["id"] + "#paired", "sk": str(centre)}, ConditionExpression="attribute_not_exists(pk)")
    except ClientError as e:
        if is_taken(e):
            raise Refused(409, "Another device is already paired for this hall.")
        raise
    record(exam["id"], "hall device paired", centre=centre)
    return {"key": wrapped}


def report(exam, data):
    """What the hall says it did. Self-reported, so it shows custody, not proof."""
    centre = centre_of(exam, data.get("centre"))
    if data.get("event") not in ("opened in hall", "printed"):
        raise Refused(400, "Unknown event.")
    if not released(exam):
        raise Refused(409, "The paper is still locked.")
    record(exam["id"], data["event"], centre=centre, **({"students_seated": True} if data["event"] == "opened in hall" else {}))
    return {"ok": True}


def trace(exam_id, raw):
    photo = cv2.imdecode(np.frombuffer(raw, np.uint8), 0) if raw else None
    if photo is None:
        raise Refused(400, "That file could not be opened as an image.")
    if exam_id == "sample":
        words, prefix = json.loads(read("words.json")), ""
    else:
        exam = find(exam_id)
        if not released(exam):
            raise Refused(409, "This paper is still locked, so there is no readable copy to trace yet.")
        paper = json.loads(base64.b64decode(tlock({"open": read(f"exams/{exam_id}/paper.tle").decode(), "round": exam["round"]})))
        words, prefix = paper["words"], paper["secret"] + "/"
    codes = np.stack([L.code(f"{prefix}{c}", len(words)) for c in range(L.CENTRES)])
    centre, score, used = L.trace(photo, L.render(words), words, codes)
    out = {"centre": centre, "score": round(score, 1), "words": used}
    if exam_id != "sample":
        record(exam_id, "photo traced", **out)
    return out


def route(method, path, raw, query):
    if method == "GET" and path == "/exams":
        return exams()[:10]
    if method == "GET" and path == "/warm":
        return tlock({"lock": [], "round": 1})       # loads Node before anyone clicks, or the first lock takes 19 s
    if method == "POST" and path == "/trace":
        return trace(query.get("exam", "sample"), raw)
    data = {}
    if method == "POST":
        try:
            data = json.loads(raw)
        except ValueError:
            data = None
        if not isinstance(data, dict):
            raise Refused(400, "The request is not valid JSON.")
        if path == "/exams":
            return create(data)
    m = re.fullmatch(r"/exams/([^/]+)/(log|pair|report|locked)", path)
    if not m:
        raise Refused(404, "Not found.")
    exam, action = find(m[1]), m[2]
    if method == "POST" and action in ("pair", "report"):
        return {"pair": pair, "report": report}[action](exam, data)
    if method == "GET" and action == "log":
        return log(exam["id"])
    if method == "GET" and action == "locked":
        centre = centre_of(exam, int(query["centre"]) if query.get("centre", "").isdigit() else None)
        return {"locked": read(f"exams/{exam['id']}/{centre}.tle").decode()}
    raise Refused(404, "Not found.")


def handler(event, context):
    method, path = event["requestContext"]["http"]["method"], event["rawPath"]
    if method == "GET" and path in TYPES:
        name, kind = TYPES[path]
        return {"statusCode": 200, "headers": {"content-type": kind}, "body": b64((HERE / "static" / name).read_bytes()), "isBase64Encoded": True}
    body = event.get("body") or ""
    raw = base64.b64decode(body) if event.get("isBase64Encoded") else body.encode()
    try:
        status, out = 200, route(method, path, raw, event.get("queryStringParameters") or {})
    except Refused as e:
        status, out = e.status, {"error": e.message}
    return {"statusCode": status, "headers": {"content-type": "application/json", "cache-control": "no-store"}, "body": json.dumps(out)}
