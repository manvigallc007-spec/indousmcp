-- 068: what the paid AI model (Claude) cost, per local day and model, so llm_budget.py can stop
-- using it once the daily cap (PAID_LLM_DAILY_CAP_USD, default $5) is reached. Groq and Gemini are
-- free and are not recorded. Idempotent.
CREATE TABLE IF NOT EXISTS llm_spend (
    day            DATE          NOT NULL,
    provider       TEXT          NOT NULL,
    model          TEXT          NOT NULL,
    calls          INT           NOT NULL DEFAULT 0,
    input_tokens   BIGINT        NOT NULL DEFAULT 0,
    output_tokens  BIGINT        NOT NULL DEFAULT 0,
    cost_usd       NUMERIC(12,6) NOT NULL DEFAULT 0,
    cap_alerted_at TIMESTAMPTZ,
    updated_at     TIMESTAMPTZ   NOT NULL DEFAULT now(),
    PRIMARY KEY (day, provider, model)
);
