CREATE POLICY reserve_only ON forecasts AS RESTRICTIVE FOR INSERT TO ds_app
WITH CHECK (
    response->>'source'='seasonal'
    AND response->>'model_version'='season-1'
    AND response->'fallback'='true'::jsonb
    AND response->>'scenario_id' ~ '^sc-[0-9a-f]{64}$'
    AND object_key=network||'/'||store||'/scenarios/'||(response->>'scenario_id')||'.json'
);
GRANT INSERT ON forecasts TO ds_app;
