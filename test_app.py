"""Run: python test_app.py   (needs: npm run build, pip install boto3 "moto[dynamodb,s3]"). AWS is simulated; the drand key is real."""
import base64, hashlib, json, os, subprocess
from datetime import timedelta
from pathlib import Path

os.environ.update(BUCKET="papers", TABLE="t", AWS_DEFAULT_REGION="us-east-1", AWS_ACCESS_KEY_ID="x", AWS_SECRET_ACCESS_KEY="x")
import boto3, cv2, numpy as np
from moto import mock_aws
import app, leaktrace as L

# Round 1000 of drand quicknet, published in 2023: the one real key this test needs.
KEY = "b44679b9a59af2ec876b1a6b1ad52ea9b1615fc3982b19576350f93447cb1125e342b73a8dd2bacbe47e4b6b63ed5e39"
NODE = """import{webcrypto as c}from'crypto';const p=await c.subtle.generateKey({name:'RSA-OAEP',modulusLength:2048,publicExponent:new Uint8Array([1,0,1]),hash:'SHA-256'},true,['encrypt','decrypt']);
console.log(Buffer.from(await c.subtle.exportKey('spki',p.publicKey)).toString('base64'))"""


def call(method, path, body=b"", **query):
    raw = body if isinstance(body, bytes) else json.dumps(body).encode()
    r = app.handler({"requestContext": {"http": {"method": method}}, "rawPath": path, "isBase64Encoded": True,
                     "body": base64.b64encode(raw).decode(), "queryStringParameters": query}, None)
    return r["statusCode"], json.loads(r["body"])


def unbroken(rows):
    prev = ""
    for r in rows:
        if r["prev"] != prev or r["hash"] != hashlib.sha256(f"{prev}\n{r['body']}".encode()).hexdigest():
            return False
        prev = r["hash"]
    return True


with mock_aws():
    boto3.client("s3").create_bucket(Bucket="papers")
    keys = [dict(AttributeName=n, KeyType=t) for n, t in (("pk", "HASH"), ("sk", "RANGE"))]
    boto3.client("dynamodb").create_table(TableName="t", KeySchema=keys, BillingMode="PAY_PER_REQUEST",
                                          AttributeDefinitions=[dict(AttributeName=n, AttributeType="S") for n in ("pk", "sk")])
    for bad in (0, 1441, "5", True, None):
        assert call("POST", "/exams", {"minutes": bad})[0] == 400, bad
    assert call("POST", "/exams", b"[]")[0] == 400
    assert call("GET", "/warm") == (200, [])
    status, exam = call("POST", "/exams", {"minutes": 5})
    assert status == 200, exam
    path, centre = f"/exams/{exam['id']}", exam["centres"][0]
    assert "codes" not in call("GET", "/exams")[1][0], "pairing codes must not be public"

    # Before the exam: nothing readable is stored and nothing opens.
    stored = [app.read(o["Key"]) for o in boto3.client("s3").list_objects_v2(Bucket="papers")["Contents"]]
    assert len(stored) == 5 and all(s.startswith(b"-----BEGIN AGE ENCRYPTED FILE") for s in stored)
    locked = call("GET", path + "/locked", centre=str(centre))[1]["locked"]
    try:
        app.tlock({"open": locked, "key": KEY})
        raise SystemExit("opened early")
    except RuntimeError as e:
        assert "too early" in str(e)
    assert call("POST", "/trace", b"x", exam=exam["id"])[0] == 400
    photo = cv2.imencode(".jpg", np.zeros((50, 50), np.uint8))[1].tobytes()
    assert call("POST", "/trace", photo, exam=exam["id"])[0] == 409
    assert call("POST", path + "/report", {"centre": centre, "event": "opened in hall"})[0] == 409

    # Pairing: right code, once.
    public = subprocess.run(["node", "--input-type=module", "-e", NODE], capture_output=True, text=True, check=True).stdout.strip()
    ask = {"centre": centre, "code": exam["codes"][str(centre)], "publicKey": public}
    assert call("POST", path + "/pair", {**ask, "code": "nope"})[0] == 403
    assert call("POST", path + "/pair", {**ask, "publicKey": "junk"})[0] == 400
    assert call("POST", path + "/pair", {**ask, "centre": 0})[0] == 400
    assert call("POST", path + "/pair", ask)[0] == 200
    assert call("POST", path + "/pair", ask)[0] == 409

    # After the exam starts. Lock to round 1000 so the real published key opens it.
    real_tlock, clock = app.tlock, app.now
    app.tlock = lambda job: real_tlock({**job, "round": 1000} if "lock" in job else {**job, "key": KEY} if "open" in job else job)
    page = {}
    real_render = L.render
    L.render = lambda words, c=None, **k: page.setdefault(c and int(str(c).split("/")[-1]), real_render(words, c, **k)) if c else real_render(words)
    exam = call("POST", "/exams", {"minutes": 1})[1]
    path, centre = f"/exams/{exam['id']}", exam["centres"][2]
    app.now = lambda: clock() + timedelta(minutes=2)
    leak = L.fake_photo(page[centre], np.random.default_rng(3), *L.CONDITIONS["WhatsApp"])
    status, found = call("POST", "/trace", cv2.imencode(".jpg", leak)[1].tobytes(), exam=exam["id"])
    assert (status, found["centre"]) == (200, centre), found
    sealed = base64.b64decode(real_tlock({"open": call("GET", path + "/locked", centre=str(centre))[1]["locked"], "key": KEY}))
    assert not sealed.startswith(b"\x89PNG"), "the time key alone must not open a centre's copy"
    for event in ("opened in hall", "printed"):
        assert call("POST", path + "/report", {"centre": centre, "event": event})[0] == 200
    assert call("POST", path + "/report", {"centre": centre, "event": "anything"})[0] == 400

    # The log: edit, delete and reorder are all caught.
    rows = call("GET", path + "/log")[1]
    assert [json.loads(r["body"])["event"] for r in rows] == ["paper locked", "photo traced", "opened in hall", "printed"]
    assert unbroken(rows)
    edited = [dict(r) for r in rows]; edited[1]["body"] = edited[1]["body"].replace(str(centre), "1")
    assert not unbroken(edited) and not unbroken(rows[:1] + rows[2:]) and not unbroken([rows[0], rows[2], rows[1], rows[3]])
    assert call("GET", "/exams/..%2F/log")[0] == 404
print("all checks passed")
