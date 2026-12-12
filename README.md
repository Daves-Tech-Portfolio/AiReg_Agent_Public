# AI Regulatory Research Agent

[Try the live Agent](https://airegresearchagent.vercel.app/) · [Browse official sources](https://airegragsystem.vercel.app/) · [How this system works](https://airegragsystem.vercel.app/how-it-works)

The Agent helps someone understand which AI regulations and guidance to read for a product or activity. It turns a scenario into a cited research brief with a plain-language summary, relevant passages, links to the issuing authority, and open questions. The chat can ask for clarification and export a brief to PDF.

## How it works

FastAPI validates the scenario and starts a bounded LangGraph workflow. A checkpoint lets the same run resume after clarification. A read-only tool sends scoped queries to the Index, using hybrid keyword and vector retrieval by default. The Agent pins a run to its first evidence release and checks citation references before presenting the brief. If a product URL is provided, the Agent treats the extracted product context as untrusted input. Regulatory findings depend on the Index evidence.

For supported hiring and UK spending-app questions, the Agent checks separate issues within the same search budget. A German hiring brief can link to AI Act Annex III and GDPR Article 22, ask about meaningful human review, and flag that it could not verify domestic works-council rules. The chat and PDF show the accepted sources and any material gaps.

The [Regulatory Index](https://github.com/Daves-Tech-Portfolio/AiReg_RAG-system_Public) owns publication and retrieval. The [retrieval benchmark](https://airegragsystem.vercel.app/how-it-works#retrieval-benchmark) reports provision retrieval. The separate evaluation harness checks workflow behaviour and evidence grounding. See the [Agent architecture](docs/architecture.md), [PDF dependency licences](docs/pdf-export-licenses.txt), and [source notices](SOURCE-NOTICES.md).

## Architecture decisions

The [Agent decision records](docs/architecture.md) cover the bounded graph, evidence ownership, public access, and [request-based execution](docs/architecture.md#agt-adr-04--run-research-on-demand-with-bounded-concurrency). The live [AgenticAF design table](https://airegragsystem.vercel.app/how-it-works#design-controls) shows the system-wide decisions, controls, and limits.

See [Data retention and PDF downloads](docs/data-retention.md) for what the demo stores and how run expiry and cleanup work.

The live chat accepts a [company website or a scenario](docs/expanded-research.md#company-website-research) without sign-in. It reads first-party pages for company context, then searches the official Index in Hybrid or Keyword mode. When the evidence supports an executive brief, the chat offers a PDF with the official links, available quotations and open questions.

## Run locally

Use Python 3.12 and [uv](https://docs.astral.sh/uv/).

```sh
uv sync --locked
uv run --locked python -m unittest discover -s tests -v
uv run --locked uvicorn app:app --host 127.0.0.1 --port 3000
```

Open [the local Agent](http://127.0.0.1:3000/) and choose **See example research reports** to read and download the hypothetical Google and Tesco UK briefs. Use the [local workflow examples](docs/operations.md#local-workflow-examples) to run the graph against fixture evidence from the CLI. The CI workflow adds disposable PostgreSQL for checkpoint and public admission tests. The live site connects the graph to the deployed Index and a model service.

The brief identifies sources worth reading and questions to investigate. Confirm applicability with qualified counsel.
