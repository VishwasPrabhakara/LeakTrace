"""Train the locator on SageMaker, wait, and download it. Costs well under $2 of credits and stops itself.

  python sagemaker_train.py
"""
import argparse, io, json, subprocess, tarfile, time
from pathlib import Path

import boto3

HERE = Path(__file__).parent


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--steps", type=int, default=3000)
    ap.add_argument("--instance", default="ml.m5.xlarge")
    a = ap.parse_args()
    out = {k: v["value"] for k, v in json.loads(subprocess.run(["terraform", "output", "-json"], cwd=HERE, capture_output=True, text=True, check=True).stdout).items()}
    region, bucket, name = out["region"], out["bucket"], time.strftime("leaktrace-%Y%m%d-%H%M%S")
    s3, sm = boto3.client("s3", region_name=region), boto3.client("sagemaker", region_name=region)

    code = io.BytesIO()
    with tarfile.open(fileobj=code, mode="w:gz") as tar:
        for f in ("train.py", "leaktrace.py"):
            tar.add(HERE / f, f)
        need = b"opencv-python-headless\npillow>=10.1\nonnx\n"
        info = tarfile.TarInfo("requirements.txt")
        info.size = len(need)
        tar.addfile(info, io.BytesIO(need))
    s3.put_object(Bucket=bucket, Key=f"training/{name}/code.tar.gz", Body=code.getvalue())

    sm.create_training_job(
        TrainingJobName=name, RoleArn=out["training_role"],
        AlgorithmSpecification={
            "TrainingImage": f"763104351884.dkr.ecr.{region}.amazonaws.com/pytorch-training:2.6.0-cpu-py312-ubuntu22.04-sagemaker",
            "TrainingInputMode": "File",
            "MetricDefinitions": [{"Name": "loss", "Regex": r"loss ([0-9.]+);"}, {"Name": "right_cell", "Regex": r"right_cell ([0-9.]+);"}]},
        HyperParameters={"steps": str(a.steps), "sagemaker_program": json.dumps("train.py"),
                         "sagemaker_submit_directory": json.dumps(f"s3://{bucket}/training/{name}/code.tar.gz")},
        ResourceConfig={"InstanceType": a.instance, "InstanceCount": 1, "VolumeSizeInGB": 20},
        StoppingCondition={"MaxRuntimeInSeconds": 5 * 3600},          # a hard stop, so it cannot keep spending
        OutputDataConfig={"S3OutputPath": f"s3://{bucket}/training"})
    print(f"started {name}\nwatch it: https://{region}.console.aws.amazon.com/sagemaker/home?region={region}#/jobs/{name}")

    last = None
    while True:
        job = sm.describe_training_job(TrainingJobName=name)
        latest = {m["MetricName"]: round(m["Value"], 3) for m in job.get("FinalMetricDataList", [])}
        line = f"{job['SecondaryStatus']} {latest or ''}"
        if line != last:
            print(time.strftime("%H:%M"), line, flush=True)
            last = line
        if job["TrainingJobStatus"] in ("Completed", "Failed", "Stopped"):
            break
        time.sleep(30)
    if job["TrainingJobStatus"] != "Completed":
        raise SystemExit(f"{job['TrainingJobStatus']}: {job.get('FailureReason', 'no reason given')}")
    model = s3.get_object(Bucket=bucket, Key=f"training/{name}/output/model.tar.gz")["Body"].read()
    with tarfile.open(fileobj=io.BytesIO(model)) as tar:
        (HERE / "locator.onnx").write_bytes(tar.extractfile(next(m for m in tar if m.name.endswith("locator.onnx"))).read())
    print(f"saved locator.onnx after {job.get('BillableTimeInSeconds', 0) / 60:.0f} billed minutes")


if __name__ == "__main__":
    main()
