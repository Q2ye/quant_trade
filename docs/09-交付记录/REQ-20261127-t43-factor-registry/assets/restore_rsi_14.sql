-- T4-3 M2 修复：还原 rsi_14 的既有元数据（首轮 apply 用 ON CONFLICT DO UPDATE 误改）
-- 依据：主 seed 行 'f0010000-0000-0000-0000-000000000006'（docs/sql/seed_factor_definitions.sql:19）
-- 只动这一行：其余 93 行与主 seed 声明一致（2026-11-27 实测，见 assets/factor_definitions_before_apply_*.json）
UPDATE factor_definitions
SET factor_name = 'RSI(14)',
    factor_type = 'technical',
    category = '动量',
    description = '14日相对强弱指标',
    formula = 'RSI(close, 14)',
    parameters = '{"window": 14}'::JSONB,
    data_requirements = '{"required": ["close"]}'::JSONB,
    updated_at = CURRENT_TIMESTAMP
WHERE factor_code = 'rsi_14';
