-- 保留业务配置，不迁移操作审计。新版本完成初始化后、旧写入停用后显式执行。
-- 此脚本仅写 strategy_versions，不删除、修改或归档 audit_events。
INSERT INTO strategy_versions (strategy_id, version, name, market, template_id, parameters)
SELECT id, version, name, market, template_id, parameters FROM strategies
ON CONFLICT (strategy_id, version) DO NOTHING;

DO $$
BEGIN
    IF to_regclass(format('%I.audit_events', current_schema())) IS NULL THEN
        RETURN;
    END IF;

    WITH snapshots AS (
        SELECT e.entity_id, e.id, e.created_at, snapshot.value AS config
        FROM audit_events e
        CROSS JOIN LATERAL (
            VALUES (e.payload::jsonb -> 'configuration'),
                   (e.payload::jsonb -> 'previous_configuration')
        ) AS snapshot(value)
        WHERE e.event_type IN ('strategy.created', 'strategy.configuration_updated')
    ), valid AS (
        SELECT s.entity_id, s.id, s.created_at,
               CASE WHEN (s.config ->> 'version') ~ '^[1-9][0-9]{0,17}$'
                    THEN (s.config ->> 'version')::bigint END AS version,
               s.config ->> 'name' AS name, s.config ->> 'market' AS market,
               s.config ->> 'template_id' AS template_id,
               (s.config -> 'parameters')::text AS parameters
        FROM snapshots s
        JOIN strategies live ON live.id = s.entity_id
        WHERE s.config ->> 'id' = s.entity_id
          AND s.config ->> 'market' IN ('US', 'CN')
          AND jsonb_typeof(s.config -> 'parameters') = 'object'
          AND s.config ->> 'name' IS NOT NULL
          AND s.config ->> 'template_id' IS NOT NULL
    )
    INSERT INTO strategy_versions (strategy_id, version, name, market, template_id, parameters)
    SELECT DISTINCT ON (entity_id, version) entity_id, version, name, market, template_id, parameters
    FROM valid WHERE version IS NOT NULL
    ORDER BY entity_id, version, created_at DESC, id DESC
    ON CONFLICT (strategy_id, version) DO NOTHING;
END $$;
