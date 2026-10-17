# ReportAgent

ReportAgent generates IEEE 829 software test reports from test artifacts. It uses five agents
(Planning, Reader, Searcher, Writer, Validator) coordinated by an Orchestrator. This repository
contains the implementation, the experimental dataset, and the single-pass baseline used in the
paper.

## Repository layout

```
.
├── experiment/
│   ├── main.py              # entry point for the multi-agent pipeline
│   ├── single_pass.py       # single-pass baseline (one LLM call, no tools)
│   ├── requirements.txt
│   ├── .env.example
│   ├── config/
│   │   ├── experiment.json  # model and variant settings
│   │   ├── experiment.yaml
│   │   └── standards/
│   │       └── ieee829.json # IEEE 829 section specification
│   └── src/
│       ├── orchestrator.py
│       ├── agents/          # planning, reader, searcher, writer, validator
│       ├── data/loader.py   # artifact parsers
│       ├── llm/             # API client, data tools, chart tools
│       ├── evaluation/
│       ├── export/          # Word exporter
│       └── utils/
└── dataset/
    └── software/
        ├── P1_social_app/
        ├── P2_flutter_ecommerce/
        ├── P3_testquery_cli/
        ├── P4_express_rest_api/
        └── P5_thefuck/
```

Each project under `dataset/software/` has its source tree and an `artifacts/` folder with
the test artifacts consumed by the system (test execution reports, defect records, coverage
reports, static-analysis output, and, for P1, Locust performance data).

## Setup

Python 3.10 or newer.

```bash
cd experiment
pip install -r requirements.txt
cp .env.example .env        # then fill in your API keys
```

The model provider and model name for each variant are set in `config/experiment.json`.
By default the pipeline uses the DeepSeek API. Set `DEEPSEEK_API_KEY` in `.env`, or pass
`--provider` and `--model` on the command line.

The backbone model can be overridden per run:

```bash
# ReportAgent-Large with the DeepSeek-V4-Pro backbone used in the paper
python main.py --project P1_social_app --variant reportagent_large --model deepseek-v4-pro

# Same pipeline with the lighter DeepSeek-V4-Flash backbone
python main.py --project P1_social_app --variant reportagent_large --model deepseek-v4-flash
```

For ReportAgent-Small, point the client at an OpenAI-compatible endpoint that serves
Llama-3.1-70B:

```bash
python main.py --project P1_social_app --variant reportagent_small \
  --provider openai --api-base <endpoint-url> --model Llama-3.1-70B-Instruct
```
