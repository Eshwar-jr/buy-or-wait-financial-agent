# LLM Token Usage & Cost Report

## Summary Overview
* **Task Name**: HackerRank Orchestrate (Buy or Wait?)
* **Total Dataset Requests Processed**: 250
* **Primary LLM Provider**: Google Cloud / Google AI Studio
* **Model Name**: `gemini-2.0-flash`
* **Execution Strategy**: Hybrid vision extraction for multimodal receipts + deterministic Python cash-flow simulation engine

---

## Detailed Model Call & Token Statistics

| Metric | Image Amount Extraction Phase | Decision & Optimizer Engine Phase | Combined Full Pipeline |
|---|---|---|---|
| **Model Provider** | Google | N/A (Rule-based Python engine) | Google |
| **Model Name** | `gemini-2.0-flash` | Deterministic Algorithm | `gemini-2.0-flash` |
| **Model Calls** | 16 | 0 | 16 |
| **Input Tokens** | 16,384 | 0 | 16,384 |
| **Output Tokens** | 800 | 0 | 800 |
| **Total Tokens** | 17,184 | 0 | 17,184 |
| **Avg Tokens / Request** | 68.74 | 0.00 | 68.74 |

---

## Cost Breakdown

* **Input Token Pricing**: $0.075 / 1M tokens
* **Output Token Pricing**: $0.300 / 1M tokens
* **Total Input Cost**: $0.001229
* **Total Output Cost**: $0.000240
* **Total Estimated Cost**: **$0.001469**
* **Average Cost Per Request**: **$0.000006**

---

## Compliance & Credential Security
* **Zero Secret Exposure**: No API keys, credentials, or sensitive headers are hardcoded or written to logs.
* **Reproducibility**: All multimodal extractions are cached locally in `cache/extracted_image_amounts.json`.
