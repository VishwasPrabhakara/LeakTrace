# LeakTrace

[![tests](https://github.com/VishwasPrabhakara/LeakTrace/actions/workflows/test.yml/badge.svg)](https://github.com/VishwasPrabhakara/LeakTrace/actions/workflows/test.yml) · **[Live demo](https://hw5blhnn05.execute-api.ap-south-1.amazonaws.com/)** (dummy papers only)

An exam paper nobody can open early, that opens only in the exam hall, and that points back to its centre if a photo leaks.

## Why

This project was inspired by paper leaks in India:

- **NEET-UG 2026:** the 3 May exam was cancelled on 12 May after a leak, affecting more than 22 lakh candidates. ([summary](https://en.wikipedia.org/wiki/2026_NEET_controversy), [OneIndia](https://www.oneindia.com/india/neet-ug-2026-row-what-are-the-major-entrance-and-recruitment-exams-cancelled-over-paper-leaks-in-th-8085043.html))
- **NEET-UG 2024:** the CBI said a paper was stolen at a Hazaribagh exam centre on the morning of the exam. The Supreme Court found too little evidence of a widespread leak to order a re-test. ([CBI](https://scroll.in/latest/1071236/neet-ug-question-paper-stolen-from-school-in-jharkhands-hazaribagh-on-morning-of-exam-cbi), [court](https://scroll.in/latest/1071099/sc-rules-out-re-examination-of-2024-neet-ug-says-not-enough-evidence-to-show-widespread-paper-leak))
- **Karnataka II PU Chemistry, 2016:** the paper leaked twice in ten days, and about 1.74 lakh students waited for a third date. ([Business Standard](https://www.business-standard.com/article/news-ians/pu-chemistry-re-exam-held-in-karnataka-116041200853_1.html))
- **Across India:** an Indian Express investigation counted 41 recruitment exam leaks in 15 states over five years, affecting 1.4 crore applicants. ([reported by Scroll](https://scroll.in/article/1065184/why-has-the-congress-promised-a-law-against-paper-leak-in-its-election-manifesto))

## How it works

1. **Lock.** The server makes a differently marked copy for each centre and locks it to a future [drand](https://www.drand.love/) round. The key doesn't exist until exam time, so nobody can open the paper early, including the server. Only locked files are stored.
2. **Pair the hall.** Each centre pairs one device with a one-time code. A second AES key exists only on that device, so a stolen file stays shut even after exam time.
3. **Open.** At exam time the invigilator confirms that students are seated. The device fetches the drand key, or accepts it typed in from an SMS, checks it and opens the paper.
4. **Log.** Every step goes into a hash-chained custody log. The browser checks the chain itself, so an edited, deleted or reordered entry shows up.
5. **Trace.** Each centre's words are nudged 0.17 mm left or right in a secret pattern. A leaked photo is lined up with the original and compared with all 4,750 patterns. A weak match returns "not sure".
6. **Locate.** If the usual matching (SIFT) can't place a poor photo, a small trained network (`locator.onnx`, 440,000 weights) finds which part of the page it shows, and the trace runs again.

```mermaid
flowchart LR
    Board["Exam board"] -->|marked copy per centre| Lock["Time lock + hall key"]
    Lock -->|locked files only| S3[("S3")]
    S3 --> Hall["Hall's paired device"]
    Drand["drand key, public at exam time"] --> Hall
    Hall --> Paper["Paper opens"]
    Paper -.->|photo leaks| Trace["Line up, compare 4,750 patterns"]
    Trace --> Result["Centre number or not sure"]
    Lock --> Log[("Custody log, DynamoDB")]
    Hall --> Log
```

Runs on AWS: Lambda (a Docker image from ECR) behind API Gateway, with S3 and DynamoDB for storage and a spending alert from Budgets. `main.tf` creates all of it.

## The locator model

Tests showed that reading the marks almost never fails. Placing a small, blurry piece on the page does, because exam lines look alike. The network learns one description per small area, so that the same place matches between a clean page and a bad photo. Training pages are generated, so labels are exact.

The model in this repository and in the live demo was trained for 1,100 steps on a CPU, with `train.py`. `sagemaker_train.py` is written for a longer run on Amazon SageMaker, but it has not been run yet: new AWS accounts start with no SageMaker training quota.

120 simulated photos of the sample page, 24 per row, all far worse than a normal phone photo:

| Very poor photo | Without model | With model | Wrong centre |
|---|---|---|---|
| A third of the page | 16 | 24 | 0 |
| A fifth, blurry | 8 | 23 | 0 |
| A fifth, blurrier | 4 | 21 | 0 |
| A tenth | 1 | 15 | 0 |
| Whole page, terrible photo | 17 | 24 | 0 |
| **Total** | **46** | **107** | **0** |

With perfect placement the total would be 116, so the model closes most of the gap. On 40 photos of 8 other generated pages it went from 30 to 38, and none of 40 unmarked pages was blamed on a centre. Run `python bench.py --photos 24` to repeat that second test at a larger size.

## Altered real photos

Measured before the locator was added. Made by code from the 4 real photos, so these are not 204 separate photos:

| Change | Photos | Right | Not sure | Other copy named |
|---|---|---|---|---|
| Tilted | 12 | 11 | 1 | 0 |
| Part of the page | 12 | 12 | 0 | 0 |
| Blurry | 12 | 12 | 0 | 0 |
| WhatsApp-style compression, once or twice | 8 | 8 | 0 | 0 |
| Glare and shadow | 40 | 40 | 0 | 0 |
| Tilted + WhatsApp | 40 | 35 | 5 | 0 |
| Part of the page + WhatsApp | 40 | 38 | 1 | 1 |
| Tilted + blurry + glare + WhatsApp | 40 | 34 | 5 | 1 |

In both "other copy" cases the photo showed two copies, and the tracer named the one above.

## Run

    pip install -r requirements.txt boto3 "moto[dynamodb,s3]"
    npm ci && npm run build
    python test_app.py                    # the whole cycle, with simulated AWS and a real drand key
    python test_leaktrace.py              # the tracer
    python leaktrace.py make              # sample copies in out/
    python leaktrace.py trace photos      # which centre?
    python train.py --steps 1100          # train the locator again (overwrites locator.onnx)
    python bench.py                       # without the locator and with it

To deploy: `terraform apply` for the image repository, push the Docker image, then `terraform apply` again.

## Files

| File | What it does |
|---|---|
| `leaktrace.py` | Marks the copies and traces a photo |
| `app.py` | The web API that runs on Lambda |
| `web/`, `static/` | Time lock, hall key and log check in the browser |
| `train.py`, `locator.onnx` | Trains the locator, and the trained model |
| `bench.py` | Compares tracing with and without the locator |
| `sagemaker_train.py` | Longer training on SageMaker (not run yet) |
| `main.tf`, `Dockerfile` | The AWS setup |
| `test_app.py`, `test_leaktrace.py` | Tests, run on every push |

## Limits

- It can't stop someone who leaks questions before the paper is locked, or who retypes the paper.
- If a photo shows two copies, only one is named.
- The hall reports its own "opened" and "printed" entries, so they are a record, not proof.
- The hash chain can't show that the newest entries were cut off. That needs a second copy of the log.
- In this demo anyone can play the exam board. A real system needs staff logins.
- Real-photo tests use 4 photos of one laptop screen. Printed pages are untested.

## Next

- A second copy of the custody log in write-once storage.
- A longer training run for the locator, kept only if it beats the current one in `bench.py`.
- Tests on photos of printed pages.

## Credits

Time lock: [drand/tlock](https://github.com/drand/tlock) through `tlock-js`. The system idea follows "Projects That Get You Hired #20" by @typicaltechy.
