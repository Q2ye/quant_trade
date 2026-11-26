-- seed_factor_definitions.sql
-- 日期: 2026-06-23 (v3: factor_code 统一对齐 StandardFactors 大写定义 — 单一真相源)
-- 说明: factor_code 与 constants.py StandardFactors + factor_calculators.py @register_factor 的 name 严格一致
--       参数化因子(ma_5, ema_12 等)通过参数提取内建参数，对应基础因子 MA/EMA/RSI 等

-- 不再 DELETE 整表：下面的 INSERT 已带 ON CONFLICT (factor_code) DO UPDATE，
-- 整文件回放只应更新本文件声明的行，不得清空其它来源（脚本/API）写入的定义。
-- T4-3 首轮评审 M1：原 DELETE 会让整文件回放净丢 18 行既有小写定义。

INSERT INTO factor_definitions (id, factor_code, factor_name, factor_type, category, description, formula, parameters, data_requirements, output_type, calculation_frequency, is_public, is_active) VALUES

-- ==================== 趋势类 ====================
('f0010000-0000-0000-0000-000000000001', 'ma_5',    '5日均线',        'technical', '趋势', '5日简单移动平均线', 'SMA(close, 5)', '{"window": 5}', '{"required": ["close"]}', 'float', 'daily', true, true),
('f0010000-0000-0000-0000-000000000002', 'ma_20',   '20日均线',       'technical', '趋势', '20日简单移动平均线', 'SMA(close, 20)', '{"window": 20}', '{"required": ["close"]}', 'float', 'daily', true, true),
('f0010000-0000-0000-0000-000000000003', 'ema_12',  '12日指数均线',    'technical', '趋势', '12日指数移动平均线', 'EMA(close, 12)', '{"window": 12}', '{"required": ["close"]}', 'float', 'daily', true, true),
('f0010000-0000-0000-0000-000000000004', 'ema_26',  '26日指数均线',    'technical', '趋势', '26日指数移动平均线', 'EMA(close, 26)', '{"window": 26}', '{"required": ["close"]}', 'float', 'daily', true, true),

-- ==================== 动量类 ====================
('f0010000-0000-0000-0000-000000000005', 'MACD',    'MACD',           'technical', '动量', 'MACD指标（12/26/9）', 'EMA(close,12)-EMA(close,26)', '{"fast": 12, "slow": 26, "signal": 9}', '{"required": ["close"]}', 'float', 'daily', true, true),
('f0010000-0000-0000-0000-000000000006', 'rsi_14',  'RSI(14)',        'technical', '动量', '14日相对强弱指标', 'RSI(close, 14)', '{"window": 14}', '{"required": ["close"]}', 'float', 'daily', true, true),
('f0010000-0000-0000-0000-000000000007', 'RET_1M',  '1月动量',    'technical', '动量', '近1个月价格收益率', '(close - close_21d) / close_21d', '{"window": 21}', '{"required": ["close"]}', 'float', 'daily', true, true),
('f0010000-0000-0000-0000-000000000008', 'RET_3M',  '3月动量',    'technical', '动量', '近3个月价格收益率', '(close - close_63d) / close_63d', '{"window": 63}', '{"required": ["close"]}', 'float', 'daily', true, true),
('f0010000-0000-0000-0000-000000000009', 'RET_6M',  '6月动量',    'technical', '动量', '近6个月价格收益率', '(close - close_126d) / close_126d', '{"window": 126}', '{"required": ["close"]}', 'float', 'daily', true, true),

-- ==================== 波动率类 ====================
('f0010000-0000-0000-0000-000000000010', 'VOL_1M', '1月波动率',  'technical', '风险', '近1个月日收益率标准差(年化)', 'std(daily_return, 21) * sqrt(252)', '{"window": 21}', '{"required": ["close"]}', 'float', 'daily', true, true),
('f0010000-0000-0000-0000-000000000011', 'VOL_3M', '3月波动率',  'technical', '风险', '近3个月日收益率标准差(年化)', 'std(daily_return, 63) * sqrt(252)', '{"window": 63}', '{"required": ["close"]}', 'float', 'daily', true, true),
('f0010000-0000-0000-0000-000000000012', 'BOLL', '布林带中轨',     'technical', '风险', '布林带中轨(20日均线)', 'SMA(close, 20)', '{"window": 20}', '{"required": ["close"]}', 'float', 'daily', true, true),

-- ==================== 成交量/流动性 ====================
('f0010000-0000-0000-0000-000000000013', 'VOLUME_RATIO',  '5日量比', 'technical', '情绪', '5日均成交量与20日均成交量比值', 'MA(vol,5) / MA(vol,20)', '{"short": 5, "long": 20}', '{"required": ["vol"]}', 'float', 'daily', true, true),
('f0010000-0000-0000-0000-000000000014', 'TURNOVER_RATE',      '5日换手率','technical', '情绪', '5日平均换手率', 'MA(turnover_rate, 5)', '{"window": 5}', '{"required": ["turnover_rate"]}', 'float', 'daily', true, true),

-- ==================== 其他技术指标 ====================
('f0010000-0000-0000-0000-000000000015', 'KDJ',   'KDJ-K',         'technical', '动量', 'KDJ指标K值(9,3,3)', 'SMA(RSV, 3)', '{"n": 9, "m1": 3, "m2": 3}', '{"required": ["high", "low", "close"]}', 'float', 'daily', true, true),
('f0010000-0000-0000-0000-000000000016', 'ATR',  'ATR(14)',       'technical', '风险', '14日平均真实波幅', 'MA(TR, 14)', '{"window": 14}', '{"required": ["high", "low", "close"]}', 'float', 'daily', true, true),

-- ==================== 估值类 ====================
('f0010000-0000-0000-0000-000000000017', 'PE',  '市盈率(TTM)',   'fundamental', '估值', '滚动市盈率', 'market_cap / net_profit_ttm', '{}', '{"required": ["close", "eps"]}', 'float', 'daily', true, true),
('f0010000-0000-0000-0000-000000000018', 'PB',      '市净率',        'fundamental', '估值', '市净率', 'market_cap / book_value', '{}', '{"required": ["close", "bps"]}', 'float', 'daily', true, true),
('f0010000-0000-0000-0000-000000000033', 'PS',      '市销率',        'fundamental', '估值', '市销率（待实现：需营收+总股本数据）', 'market_cap / revenue', '{}', '{"required": ["close", "revenue", "total_shares"]}', 'float', 'daily', true, true),

-- ==================== 质量类 ====================
('f0010000-0000-0000-0000-000000000019', 'ROE',     '净资产收益率',    'fundamental', '质量', '净资产收益率', 'net_profit / equity', '{}', '{"required": ["n_income", "total_hldr_eqy"]}', 'float', 'monthly', true, true),
('f0010000-0000-0000-0000-000000000020', 'GM', '毛利率',    'fundamental', '质量', '毛利率', '(revenue - cost) / revenue', '{}', '{"required": ["revenue", "oper_cost"]}', 'float', 'monthly', true, true),

-- ==================== 补全：基本面因子 ====================
('f0010000-0000-0000-0000-000000000021', 'ROA',     '总资产收益率',   'fundamental', '质量', '净利润/总资产', 'net_income / total_assets', '{}', '{"required": ["n_income", "total_assets"]}', 'float', 'monthly', true, true),
('f0010000-0000-0000-0000-000000000022', 'OM',      '净利率',        'fundamental', '质量', '净利润/营业收入', 'net_income / revenue', '{}', '{"required": ["n_income", "revenue"]}', 'float', 'monthly', true, true),
('f0010000-0000-0000-0000-000000000023', 'DR',      '资产负债率',     'fundamental', '风险', '总负债/总资产', 'total_liab / total_assets', '{}', '{"required": ["total_liab", "total_assets"]}', 'float', 'monthly', true, true),
('f0010000-0000-0000-0000-000000000024', 'CURRENT_RATIO', '流动比率', 'fundamental', '风险', '流动资产/流动负债', 'cur_assets / cur_liab', '{}', '{"required": ["total_cur_assets", "total_cur_liab"]}', 'float', 'monthly', true, true),
('f0010000-0000-0000-0000-000000000025', 'QUICK_RATIO',   '速动比率', 'fundamental', '风险', '(流动资产-存货)/流动负债', '(cur_assets - inventories) / cur_liab', '{}', '{"required": ["total_cur_assets", "inventories", "total_cur_liab"]}', 'float', 'monthly', true, true),
('f0010000-0000-0000-0000-000000000026', 'MC',      '流通市值',      'fundamental', '规模', '收盘价×流通股本', 'close * float_shares', '{}', '{"required": ["close", "float_shares"]}', 'float', 'daily', true, true),

-- ==================== 补全：动量/波动/技术 ====================
('f0010000-0000-0000-0000-000000000027', 'RET_12M', '12月动量',    'technical', '动量', '近12个月价格收益率', '(close - close_252d) / close_252d', '{"window": 252}', '{"required": ["close"]}', 'float', 'daily', true, true),
('f0010000-0000-0000-0000-000000000028', 'VOL_12M', '12月波动率',  'technical', '风险', '近12个月日收益率标准差(年化)', 'std(daily_return, 252) * sqrt(252)', '{"window": 252}', '{"required": ["close"]}', 'float', 'daily', true, true),
('f0010000-0000-0000-0000-000000000029', 'SHARPE_RATIO', '滚动夏普比率', 'technical', '风险', '(年化收益-无风险利率)/年化波动率', '(annual_ret - rf) / annual_vol', '{"window": 252, "risk_free_rate": 0.03}', '{"required": ["close"]}', 'float', 'daily', true, true),
('f0010000-0000-0000-0000-000000000034', 'BETA',    'Beta系数',      'technical', '风险', '个股相对市场的系统性风险，基于60日滚动窗口', 'cov(ret_i, ret_m) / var(ret_m)', '{"window": 60}', '{"required": ["close"]}', 'float', 'daily', true, true),

-- ==================== 补全：基础版本（无参数后缀）====================
('f0010000-0000-0000-0000-000000000030', 'MA',     '20日均线(默认)', 'technical', '趋势', '20日简单移动平均线', 'SMA(close, 20)', '{"window": 20}', '{"required": ["close"]}', 'float', 'daily', true, true),
('f0010000-0000-0000-0000-000000000031', 'EMA',    '12日指数均线(默认)', 'technical', '趋势', '12日指数移动平均线', 'EMA(close, 12)', '{"window": 12}', '{"required": ["close"]}', 'float', 'daily', true, true),
('f0010000-0000-0000-0000-000000000032', 'RSI',    'RSI(14)',      'technical', '动量', '14日相对强弱指标', 'RSI(close, 14)', '{"window": 14}', '{"required": ["close"]}', 'float', 'daily', true, true)
ON CONFLICT (factor_code) DO UPDATE SET
    factor_name = EXCLUDED.factor_name,
    factor_type = EXCLUDED.factor_type,
    category = EXCLUDED.category,
    description = EXCLUDED.description,
    formula = EXCLUDED.formula,
    parameters = EXCLUDED.parameters,
    data_requirements = EXCLUDED.data_requirements,
    output_type = EXCLUDED.output_type,
    calculation_frequency = EXCLUDED.calculation_frequency;
    -- 注意: is_public 和 is_active 不在此处更新，由用户通过 API 控制

-- >>> T4-3 ADDITIVE
-- T4-3（17 号 §2-7）：把 factor_data 中已产出但未注册的小写技术因子补登记。
-- 只补充：ON CONFLICT DO NOTHING，绝不改写既有行（含 rsi_14 的 parameters）。
-- 幂等：重复执行不新增、不修改任何既有元数据；既有行的 is_active 也不会被重置。
-- 生成器：quant_server/scripts/data/seed_factor_definitions_etf.py（共 43 条）

INSERT INTO factor_definitions (
    id, factor_code, factor_name, factor_type, category, description, formula,
    parameters, data_requirements, output_type, calculation_frequency, is_public, is_active
) VALUES
('dbc1c4c9-b271-51b3-97be-457aceab56a7', 'amount_change_5d', '成交额变化', 'technical', 'etf_bottom', 'amount / mean(amount, 5)', 'amount / MA(amount, 5)', '{}'::JSONB, '{"required": ["ohlcv"]}'::JSONB, 'float', 'daily', TRUE, TRUE),
('9b95b0e6-2871-54b4-8f53-91068de4c09d', 'amplitude_5d', '5日平均振幅', 'technical', 'etf_bottom', 'mean((high-low)/pre_close, 5)', 'mean((h-l)/pre_close, 5)', '{}'::JSONB, '{"required": ["ohlcv"]}'::JSONB, 'float', 'daily', TRUE, TRUE),
('d904bc97-bb6d-57d8-8944-1c2c5e1b6b62', 'atr_14', 'ATR(14)', 'technical', 'etf_bottom', '14日平均真实波幅，衡量绝对波动幅度', 'ATR(period=14)', '{}'::JSONB, '{"required": ["ohlcv"]}'::JSONB, 'float', 'daily', TRUE, TRUE),
('db60616d-fabb-51c5-850f-827abfd3e2b7', 'atr_ratio', '多周期ATR比率', 'technical', 'etf_bottom', 'ATR(5) / ATR(20)，短期波动放大=regime转换领先信号；值>1→波动扩张(趋势启动)，<1→波动收缩(震荡)', 'ATR(5) / ATR(20)', '{}'::JSONB, '{"required": ["ohlcv"]}'::JSONB, 'float', 'daily', TRUE, TRUE),
('2c29e972-108a-5ecd-b9b7-95b7a299687a', 'atr_ratio_20', 'ATR相对值', 'technical', 'etf_bottom', 'ATR(14) / close，值越高→波动相对大', 'ATR14 / close', '{}'::JSONB, '{"required": ["ohlcv"]}'::JSONB, 'float', 'daily', TRUE, TRUE),
('55620bb0-e222-5453-aece-dd3bec6b8dde', 'boll_pct_b', '布林带%B', 'technical', 'etf_bottom', '(close - BOLL_lower) / (BOLL_upper - BOLL_lower)', '(close - lower) / (upper - lower)', '{}'::JSONB, '{"required": ["ohlcv"]}'::JSONB, 'float', 'daily', TRUE, TRUE),
('b2d2f5ec-f0ff-5912-bd06-fe58f379db13', 'boll_width', '布林带宽', 'technical', 'etf_bottom', '(BOLL_upper - BOLL_lower) / BOLL_mid，高值→高波动', '(upper - lower) / mid', '{}'::JSONB, '{"required": ["ohlcv"]}'::JSONB, 'float', 'daily', TRUE, TRUE),
('eef5f5d5-0541-5ce0-98fc-dfe2baad1ca7', 'breadth_ratio', '上涨家数占比（越大越好）', 'macro', 'market_state', '全市场当日上涨家数 / 总家数，市场宽度', 'advancing_count / total_count', '{}'::JSONB, '{"required": ["pct_chg"], "scope": "all_a_shares"}'::JSONB, 'float', 'daily', TRUE, TRUE),
('fef291ec-034e-5d7d-96ca-7d94c6a3dc7f', 'close_to_low_20d', '收盘相对20日低点', 'technical', 'etf_bottom', '(close - min(low,20)) / close，接近0→靠近低点', '(close - min_low_20) / close', '{}'::JSONB, '{"required": ["ohlcv"]}'::JSONB, 'float', 'daily', TRUE, TRUE),
('b8ba9fd2-59e2-5371-801d-7f994449263a', 'consecutive_down_days', '连续下跌天数', 'technical', 'etf_bottom', '连续 close < pre_close 的天数', 'sum(close < pre_close, consecutive)', '{}'::JSONB, '{"required": ["ohlcv"]}'::JSONB, 'float', 'daily', TRUE, TRUE),
('30530730-aa41-50d5-bd21-bdd58de81ebc', 'drawdown_120d', '120日回撤', 'technical', 'etf_bottom', '(close - max(high,120)) / max(high,120)', '(close - max_high_120) / max_high_120', '{}'::JSONB, '{"required": ["ohlcv"]}'::JSONB, 'float', 'daily', TRUE, TRUE),
('951c1537-79d9-59f5-81fb-8ce5f8958202', 'drawdown_20d', '20日回撤', 'technical', 'etf_bottom', '(close - max(high,20)) / max(high,20)，负值越大→超跌', '(close - max_high_20) / max_high_20', '{}'::JSONB, '{"required": ["ohlcv"]}'::JSONB, 'float', 'daily', TRUE, TRUE),
('3e85e4b9-006f-547c-b50d-71c1455e3002', 'drawdown_60d', '60日回撤', 'technical', 'etf_bottom', '(close - max(high,60)) / max(high,60)', '(close - max_high_60) / max_high_60', '{}'::JSONB, '{"required": ["ohlcv"]}'::JSONB, 'float', 'daily', TRUE, TRUE),
('82b54d1d-c196-5e06-a781-d4535872efc9', 'drawdown_accel', '回撤加速度', 'technical', 'etf_bottom', '20日回撤的5日变化: drawdown_20d - drawdown_20d_5d_ago，负值=加速下跌', 'drawdown_20d - shift(drawdown_20d, 5)', '{}'::JSONB, '{"required": ["ohlcv"]}'::JSONB, 'float', 'daily', TRUE, TRUE),
('7aa33393-2249-57f3-b3a5-5609d03ee692', 'high_vol_days_5d', '高波动天数', 'technical', 'etf_bottom', '近5日vol>1.5x均量天数', 'count(vol > 1.5*MA20, 5)', '{}'::JSONB, '{"required": ["ohlcv"]}'::JSONB, 'float', 'daily', TRUE, TRUE),
('a3fe4a10-3f00-56a6-a980-9b650db82589', 'ma_disparity_120', '120日均线偏离', 'technical', 'etf_bottom', '(close - MA120) / MA120', '(close - MA120) / MA120', '{}'::JSONB, '{"required": ["ohlcv"]}'::JSONB, 'float', 'daily', TRUE, TRUE),
('41da23ad-aa0e-5472-ac3d-dd06a02a6cb6', 'ma_disparity_20', '20日均线偏离', 'technical', 'etf_bottom', '(close - MA20) / MA20', '(close - MA20) / MA20', '{}'::JSONB, '{"required": ["ohlcv"]}'::JSONB, 'float', 'daily', TRUE, TRUE),
('c6fe35c7-1457-5764-8764-5203df1d2356', 'ma_disparity_60', '60日均线偏离', 'technical', 'etf_bottom', '(close - MA60) / MA60', '(close - MA60) / MA60', '{}'::JSONB, '{"required": ["ohlcv"]}'::JSONB, 'float', 'daily', TRUE, TRUE),
('d70bb509-c8c9-5522-991a-1ef5bcdafdfe', 'market_regime', '市场状态（0熊/1震/2牛）', 'macro', 'market_state', 'shared.market_regime.compute_regime 的三态结果，越大越好（2=牛）', 'case: 2 if close>MA20>MA60 and MA20_slope>0; 0 if close<MA20<MA60 and MA20_slope<0; else 1', '{"indexes": ["000300.SH", "000905.SH"]}'::JSONB, '{"lookback_days": 250, "required": ["close"]}'::JSONB, 'float', 'daily', TRUE, TRUE),
('ae971371-b183-5655-8076-a4efa80d16f5', 'max_dd_duration', '最大回撤持续天数', 'technical', 'etf_bottom', '从近期高点至今的持续天数', 'days_since_rolling_peak(60)', '{}'::JSONB, '{"required": ["ohlcv"]}'::JSONB, 'float', 'daily', TRUE, TRUE),
('34a048da-8bf2-583e-9095-02a0d5b47619', 'momentum_3d', '3日动量', 'technical', 'etf_bottom', 'close / lag(close,3) - 1，短期急跌识别', 'close / lag(close,3) - 1', '{}'::JSONB, '{"required": ["ohlcv"]}'::JSONB, 'float', 'daily', TRUE, TRUE),
('f2824531-03a3-52f7-be5e-51f8eeecfa2f', 'momentum_5d', '5日动量', 'technical', 'etf_bottom', 'close / close_5d_ago - 1', 'close / lag(close,5) - 1', '{}'::JSONB, '{"required": ["ohlcv"]}'::JSONB, 'float', 'daily', TRUE, TRUE),
('d2d00ed6-89bf-5a24-bc2f-6d9c6048953a', 'momentum_score', '动量分数（越大越好）', 'macro', 'market_state', '20 日原始收益率（未标准化、未截断，负值表示下跌）', 'close[i] / close[i - window] - 1', '{"window": 20}'::JSONB, '{"lookback_days": 40, "required": ["close"]}'::JSONB, 'float', 'daily', TRUE, TRUE),
('9b72b020-ae55-55f3-8f5a-619fa662edf9', 'obv_divergence', 'OBV背离信号', 'technical', 'etf_bottom', 'close创20日新低 但 OBV未创新低 → 背离=1.0', 'close_new_low_20 AND NOT obv_new_low_20', '{}'::JSONB, '{"required": ["ohlcv"]}'::JSONB, 'float', 'daily', TRUE, TRUE),
('e75749c8-f11f-5db1-8dc0-ee4f1dd67668', 'pct_chg_abs_mean_5d', '5日绝对涨跌幅均值', 'technical', 'etf_bottom', 'mean(|pct_chg|, 5)', 'mean(abs(pct_chg), 5)', '{}'::JSONB, '{"required": ["ohlcv"]}'::JSONB, 'float', 'daily', TRUE, TRUE),
('9ed216f5-3522-59e9-b6b5-bdcbed9fb5ee', 'price_position_250d', '250日价格位置', 'technical', 'etf_bottom', '(close-min(low,250))/(max(high,250)-min(low,250))，值越低→在低位', '(close - low_250) / (high_250 - low_250)', '{}'::JSONB, '{"required": ["ohlcv"]}'::JSONB, 'float', 'daily', TRUE, TRUE),
('b1f6bb1a-e44c-5d7d-8e4b-d26a49ea7b9a', 'rsi_14', '14日RSI', 'technical', 'etf_bottom', '14日相对强弱指标，经典超买超卖', 'RSI(period=14)', '{}'::JSONB, '{"required": ["ohlcv"]}'::JSONB, 'float', 'daily', TRUE, TRUE),
('8cd793cf-56b0-5a40-af54-2a7247c067db', 'rsi_28', '28日RSI', 'technical', 'etf_bottom', '28日相对强弱指标', 'RSI(period=28)', '{}'::JSONB, '{"required": ["ohlcv"]}'::JSONB, 'float', 'daily', TRUE, TRUE),
('ffb79143-2b47-5c49-9d4d-b6f4947955d8', 'rsi_6', '6日RSI', 'technical', 'etf_bottom', '6日相对强弱指标，短期超卖信号', 'RSI(period=6)', '{}'::JSONB, '{"required": ["ohlcv"]}'::JSONB, 'float', 'daily', TRUE, TRUE),
('fbcdb76b-dff5-587d-aa0e-6887870e2471', 'rsi_low_days', 'RSI低位持续天数', 'technical', 'etf_bottom', 'RSI(14)<30 的连续天数', 'count(rsi_14 < 30, rolling_lookback)', '{}'::JSONB, '{"required": ["ohlcv"]}'::JSONB, 'float', 'daily', TRUE, TRUE),
('b559a76a-361a-59b5-8953-201a60b49209', 'std_20d', '20日波动率', 'technical', 'etf_bottom', '20日收益率标准差，衡量波动水平', 'std(ret, 20)', '{}'::JSONB, '{"required": ["ohlcv"]}'::JSONB, 'float', 'daily', TRUE, TRUE),
('d7425dfe-cce3-5b14-a311-e24047576fe1', 'trend_strength', '趋势强度（越大越好）', 'macro', 'market_state', 'MA20 斜率绝对值 / 20 日波动率 ×100，再截断到 [0, 1]（1 表示趋势最陡）', 'min(1, max(0, abs(MA20_slope) / std(returns, 20) * 100))', '{"clip": [0, 1], "scale": 100, "window": 20}'::JSONB, '{"lookback_days": 60, "required": ["close"]}'::JSONB, 'float', 'daily', TRUE, TRUE),
('6dfb3270-6b82-5e13-b317-8d070f9e33c8', 'turnover_change_5d', '换手率变化', 'technical', 'etf_bottom', 'turnover / mean(turnover, 5)', 'turnover / MA(turnover, 5)', '{}'::JSONB, '{"required": ["ohlcv"]}'::JSONB, 'float', 'daily', TRUE, TRUE),
('ae57c89d-2578-5fb4-883f-7b37a00894d0', 'vol_contraction', '波动率收缩', 'technical', 'etf_bottom', '20日波动率相对5日前的收缩比: 1 - std_20d/std_20d_5d，正值=波动收缩=底部信号', '1 - std_20d / shift(std_20d, 5)', '{}'::JSONB, '{"required": ["ohlcv"]}'::JSONB, 'float', 'daily', TRUE, TRUE),
('95cdd5d7-13b8-56ca-8803-1d6a58d8080c', 'vol_decline_corr', '量价下跌相关性', 'technical', 'etf_bottom', '近20日成交量与收益率的相关系数', 'rolling_corr(vol, ret, 20)', '{}'::JSONB, '{"required": ["ohlcv"]}'::JSONB, 'float', 'daily', TRUE, TRUE),
('c4d8dbd8-773f-5096-8ffb-22e6829a1ee7', 'vol_spike_count', '放量下跌次数', 'technical', 'etf_bottom', '近10日放量(>1.5x均量)+下跌的天数', 'count(vol > 1.5*MA20 AND ret < 0, 10)', '{}'::JSONB, '{"required": ["ohlcv"]}'::JSONB, 'float', 'daily', TRUE, TRUE),
('1550fe06-5ef3-5224-a01b-cc0acc704311', 'vol_trend', '量能趋势', 'technical', 'etf_bottom', 'MA(vol, 5) / MA(vol, 20)，放量→资金进场/趋势启动信号；值>1.2→显著放量，<0.8→缩量', 'MA(vol, 5) / MA(vol, 20)', '{}'::JSONB, '{"required": ["ohlcv"]}'::JSONB, 'float', 'daily', TRUE, TRUE),
('d4939224-1221-5700-af5e-5104fc688f4b', 'volatility_pct', '年化波动率（越大越差）', 'macro', 'market_state', '20 日收益率标准差年化', 'std(returns, 20) * sqrt(252)', '{"annualize": 252, "window": 20}'::JSONB, '{"lookback_days": 40, "required": ["close"]}'::JSONB, 'float', 'daily', TRUE, TRUE),
('4591078c-3638-55a2-9062-b2c81c5546f5', 'volume_dry_up', '缩量止跌信号', 'technical', 'etf_bottom', '连续下跌5天 + 最后3天量递减 → 供应衰竭', 'down5 AND vol_dec3', '{}'::JSONB, '{"required": ["ohlcv"]}'::JSONB, 'float', 'daily', TRUE, TRUE),
('636401e7-c11d-5a4f-a6c0-25bd27cb28db', 'volume_ma20_ratio', '量比MA20', 'technical', 'etf_bottom', 'vol / MA(vol, 20)', 'vol / MA(vol, 20)', '{}'::JSONB, '{"required": ["ohlcv"]}'::JSONB, 'float', 'daily', TRUE, TRUE),
('300a4669-f96f-51c5-878a-c9b879945ee3', 'volume_shrink_20d', '20日缩量比', 'technical', 'etf_bottom', 'vol / mean(vol,20)', 'vol / MA(vol, 20)', '{}'::JSONB, '{"required": ["ohlcv"]}'::JSONB, 'float', 'daily', TRUE, TRUE),
('675a55fa-1196-5a7d-a3ff-f1cfbadee3b0', 'volume_shrink_5d', '5日缩量比', 'technical', 'etf_bottom', 'vol / mean(vol,5)，<0.6→供应衰竭', 'vol / MA(vol, 5)', '{}'::JSONB, '{"required": ["ohlcv"]}'::JSONB, 'float', 'daily', TRUE, TRUE),
('0e30ba76-616f-5945-8318-d6d40645a8f4', 'vwap_distance', 'VWAP偏离', 'technical', 'etf_bottom', '(close - VWAP_20) / VWAP_20，负值→低于均价', '(close - vwap_20) / vwap_20', '{}'::JSONB, '{"required": ["ohlcv"]}'::JSONB, 'float', 'daily', TRUE, TRUE)
-- 只补缺失；既有定义（category/parameters/is_active…）保持不变。
ON CONFLICT (factor_code) DO NOTHING;
-- <<< T4-3 ADDITIVE
