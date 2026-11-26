-- T4-3 回滚：只删本区块真正插入的 11 行（id = 确定性 uuid5，已被 ON CONFLICT 命中过的不受影响）
-- 32 行既有定义从未被本区块改写（区块是 DO NOTHING）；rsi_14 的误改已由 restore_rsi_14.sql 还原。
-- 如需整表回退到写库前状态，用 assets/factor_definitions_before_apply_*.json 恢复。
BEGIN;
DELETE FROM factor_definitions WHERE id IN (
    'd904bc97-bb6d-57d8-8944-1c2c5e1b6b62',  -- atr_14
    'db60616d-fabb-51c5-850f-827abfd3e2b7',  -- atr_ratio
    '55620bb0-e222-5453-aece-dd3bec6b8dde',  -- boll_pct_b
    'b2d2f5ec-f0ff-5912-bd06-fe58f379db13',  -- boll_width
    '82b54d1d-c196-5e06-a781-d4535872efc9',  -- drawdown_accel
    '34a048da-8bf2-583e-9095-02a0d5b47619',  -- momentum_3d
    'ffb79143-2b47-5c49-9d4d-b6f4947955d8',  -- rsi_6
    'b559a76a-361a-59b5-8953-201a60b49209',  -- std_20d
    'ae57c89d-2578-5fb4-883f-7b37a00894d0',  -- vol_contraction
    '1550fe06-5ef3-5224-a01b-cc0acc704311',  -- vol_trend
    '636401e7-c11d-5a4f-a6c0-25bd27cb28db'  -- volume_ma20_ratio
) AND factor_code IN ('atr_14', 'atr_ratio', 'boll_pct_b', 'boll_width', 'drawdown_accel', 'momentum_3d', 'rsi_6', 'std_20d', 'vol_contraction', 'vol_trend', 'volume_ma20_ratio');
COMMIT;
