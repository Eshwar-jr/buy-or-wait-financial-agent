# Buy or Wait? — AI-Powered Financial Agent

An end-to-end hybrid financial decision system built for the HackerRank Orchestrate Hackathon.

## Architecture
1. **Multimodal Extraction Layer**: Extracts missing receipt and invoice amounts from image files using multimodal models and caches results locally in \cache/extracted_image_amounts.json\.
2. **Deterministic Cash Flow Engine**: Simulates daily account balance trajectories over a 90-day horizon, taking into account recurring calendar schedules, active bills, pending transactions, and minimum balance thresholds.
3. **Plan Optimizer & Tie-Breaker Engine**: Evaluates full payments, partial payments, installment plans, and flexible spending modifications, applying the 6-stage tie-breaker ranking protocol.

## Execution
1. Install dependencies:
   \\\ash
   pip install -r requirements.txt
   \\\
2. Run the pipeline:
   \\\ash
   python src/main.py
   \\\
   Predictions will be written to \dataset/output.csv\.
