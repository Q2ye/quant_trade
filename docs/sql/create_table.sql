-- ============================================================
-- 量化交易系统数据库完整建表脚本
-- 数据库：PostgreSQL 14+ + TimescaleDB 2.10+
-- 说明：本脚本包含所有表结构、索引、约束和TimescaleDB配置
-- 执行顺序：先执行关系表，再执行时序表转换
-- ============================================================

-- 1. 数据库和扩展设置
-- ------------------------------------------------------------

-- 注意：请先创建数据库并连接
-- CREATE DATABASE quant_trading;
-- \c quant_trading;

-- 启用TimescaleDB扩展（必须）
CREATE EXTENSION IF NOT EXISTS timescaledb CASCADE;

-- 查看扩展状态
COMMENT ON EXTENSION timescaledb IS '时序数据库扩展，用于处理高频时间序列数据';

-- ============================================================
-- 第一部分：PostgreSQL关系表（非时序数据）
-- ============================================================

-- ------------------------------------------------------------
-- 1.1 用户管理模块
-- ------------------------------------------------------------

-- 用户信息表
CREATE TABLE sys_users (
    id VARCHAR(36) PRIMARY KEY,
    username VARCHAR(50) NOT NULL UNIQUE,
    password VARCHAR(500) NOT NULL,   -- 2026-09-19 对齐 dev：原 VARCHAR(100) 偏窄
    email VARCHAR(100),
    phone VARCHAR(20),
    real_name VARCHAR(50),
    role VARCHAR(20) DEFAULT 'user' CHECK (role IN ('admin', 'user', 'guest')),
    is_active BOOLEAN DEFAULT TRUE,
    last_login TIMESTAMPTZ,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

COMMENT ON TABLE sys_users IS '系统用户信息表';
COMMENT ON COLUMN sys_users.id IS '用户ID（UUID）';
COMMENT ON COLUMN sys_users.username IS '用户名（唯一）';
COMMENT ON COLUMN sys_users.password IS '密码（BASE64加密）';
COMMENT ON COLUMN sys_users.email IS '用户邮箱';
COMMENT ON COLUMN sys_users.phone IS '手机号码';
COMMENT ON COLUMN sys_users.real_name IS '用户真实姓名';
COMMENT ON COLUMN sys_users.role IS '用户角色：admin-管理员, user-普通用户, guest-访客';
COMMENT ON COLUMN sys_users.is_active IS '账户是否激活';
COMMENT ON COLUMN sys_users.last_login IS '最后登录时间';
COMMENT ON COLUMN sys_users.created_at IS '账户创建时间';
COMMENT ON COLUMN sys_users.updated_at IS '账户信息最后更新时间';

-- 角色信息表
CREATE TABLE sys_roles (
    id VARCHAR(36) PRIMARY KEY,
    role_code VARCHAR(50) NOT NULL UNIQUE,
    role_name VARCHAR(100) NOT NULL,
    description TEXT,
    is_default BOOLEAN DEFAULT FALSE,
    permissions JSONB DEFAULT '[]'::JSONB,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

COMMENT ON TABLE sys_roles IS '系统角色表';
COMMENT ON COLUMN sys_roles.id IS '角色ID（UUID）';
COMMENT ON COLUMN sys_roles.role_code IS '角色编码（唯一）';
COMMENT ON COLUMN sys_roles.role_name IS '角色名称';
COMMENT ON COLUMN sys_roles.description IS '角色描述';
COMMENT ON COLUMN sys_roles.is_default IS '是否默认角色';
COMMENT ON COLUMN sys_roles.permissions IS '权限列表（JSON格式）';
COMMENT ON COLUMN sys_roles.created_at IS '创建时间';
COMMENT ON COLUMN sys_roles.updated_at IS '更新时间';

-- 用户角色关联表
CREATE TABLE sys_user_roles (
    id VARCHAR(36) PRIMARY KEY,
    -- ⚠️ 2026-09-19 对齐 dev：`user_id` 上**无 ON DELETE CASCADE**
    --    （本脚本原有 CASCADE → 「删用户」会级联删其角色绑定；dev 会直接拒绝）
    user_id VARCHAR(36) NOT NULL REFERENCES sys_users(id),
    role_id VARCHAR(36) NOT NULL REFERENCES sys_roles(id) ON DELETE CASCADE,
    assigned_by VARCHAR(36) REFERENCES sys_users(id),
    assigned_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (user_id, role_id)
);

COMMENT ON TABLE sys_user_roles IS '用户角色关联表（多对多关系）';
COMMENT ON COLUMN sys_user_roles.id IS '关联ID（UUID）';
COMMENT ON COLUMN sys_user_roles.user_id IS '用户ID';
COMMENT ON COLUMN sys_user_roles.role_id IS '角色ID';
COMMENT ON COLUMN sys_user_roles.assigned_by IS '分配人ID';
COMMENT ON COLUMN sys_user_roles.assigned_at IS '分配时间';

-- 用户权限表
CREATE TABLE sys_permissions (
    id VARCHAR(36) PRIMARY KEY,
    user_id VARCHAR(36) NOT NULL REFERENCES sys_users(id) ON DELETE CASCADE,
    module VARCHAR(50) NOT NULL,
    can_read BOOLEAN DEFAULT FALSE,
    can_write BOOLEAN DEFAULT FALSE,
    can_execute BOOLEAN DEFAULT FALSE,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (user_id, module)
);

COMMENT ON TABLE sys_permissions IS '用户细粒度权限表';
COMMENT ON COLUMN sys_permissions.user_id IS '外键，关联用户ID';
COMMENT ON COLUMN sys_permissions.module IS '权限所属模块（如strategy, basket, trading, market）';
COMMENT ON COLUMN sys_permissions.can_read IS '是否可读';
COMMENT ON COLUMN sys_permissions.can_write IS '是否可写';
COMMENT ON COLUMN sys_permissions.can_execute IS '是否可执行（如交易、回测）';

-- 用户偏好设置表
CREATE TABLE user_preferences (
    id VARCHAR(36) PRIMARY KEY,
    -- ⚠️ 2026-09-19 对齐 dev：去掉了 ON DELETE CASCADE（同上）
    user_id VARCHAR(36) NOT NULL REFERENCES sys_users(id) UNIQUE,
    language VARCHAR(10) DEFAULT 'zh-CN',
    timezone VARCHAR(50) DEFAULT 'Asia/Shanghai',
    theme VARCHAR(20) DEFAULT 'light',
    notification_settings JSONB DEFAULT '{"email": true, "wechat": false, "sms": false}',
    trading_settings JSONB DEFAULT '{"default_account": null, "confirm_before_trade": true}',
    display_settings JSONB DEFAULT '{"default_chart_type": "candle", "show_grid": true}',
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

COMMENT ON TABLE user_preferences IS '用户偏好设置表';
COMMENT ON COLUMN user_preferences.user_id IS '用户ID（唯一）';
COMMENT ON COLUMN user_preferences.language IS '语言设置';
COMMENT ON COLUMN user_preferences.timezone IS '时区设置';
COMMENT ON COLUMN user_preferences.theme IS '主题：light/dark';
COMMENT ON COLUMN user_preferences.notification_settings IS '通知设置（JSON）';
COMMENT ON COLUMN user_preferences.trading_settings IS '交易设置（JSON）';
COMMENT ON COLUMN user_preferences.display_settings IS '显示设置（JSON）';

-- API使用日志表
CREATE TABLE api_usage_logs (
    id VARCHAR(36) PRIMARY KEY,
    user_id VARCHAR(36) REFERENCES sys_users(id) ON DELETE SET NULL,
    api_endpoint VARCHAR(200) NOT NULL,
    method VARCHAR(10) NOT NULL,
    request_params JSONB,
    response_status INT NOT NULL,
    response_time_ms INT NOT NULL,
    ip_address VARCHAR(50),
    user_agent TEXT,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

COMMENT ON TABLE api_usage_logs IS 'API使用日志表';
COMMENT ON COLUMN api_usage_logs.user_id IS '用户ID';
COMMENT ON COLUMN api_usage_logs.api_endpoint IS 'API端点';
COMMENT ON COLUMN api_usage_logs.method IS 'HTTP方法';
COMMENT ON COLUMN api_usage_logs.request_params IS '请求参数（JSON）';
COMMENT ON COLUMN api_usage_logs.response_status IS '响应状态码';
COMMENT ON COLUMN api_usage_logs.response_time_ms IS '响应时间（毫秒）';
COMMENT ON COLUMN api_usage_logs.ip_address IS 'IP地址';
COMMENT ON COLUMN api_usage_logs.user_agent IS '用户代理';

-- 系统健康指标表
CREATE TABLE system_health_metrics (
    id VARCHAR(36) PRIMARY KEY,
    metric_type VARCHAR(50) NOT NULL,
    metric_name VARCHAR(100) NOT NULL,
    metric_value NUMERIC(18,6) NOT NULL,
    unit VARCHAR(20),
    status VARCHAR(20) DEFAULT 'normal' CHECK (status IN ('normal', 'warning', 'critical')),
    collected_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

COMMENT ON TABLE system_health_metrics IS '系统健康指标表';
COMMENT ON COLUMN system_health_metrics.metric_type IS '指标类型：cpu, memory, disk, network, database';
COMMENT ON COLUMN system_health_metrics.metric_name IS '指标名称';
COMMENT ON COLUMN system_health_metrics.metric_value IS '指标值';
COMMENT ON COLUMN system_health_metrics.unit IS '单位';
COMMENT ON COLUMN system_health_metrics.status IS '状态：normal/warning/critical';
COMMENT ON COLUMN system_health_metrics.collected_at IS '指标采集时间';

-- 许可证密钥表
CREATE TABLE license_keys (
    id VARCHAR(36) PRIMARY KEY,
    license_key VARCHAR(100) NOT NULL UNIQUE,
    license_type VARCHAR(50) NOT NULL,
    user_id VARCHAR(36) REFERENCES sys_users(id) ON DELETE SET NULL,
    max_users INT DEFAULT 1,
    max_strategies INT DEFAULT 10,
    valid_from DATE NOT NULL,
    valid_to DATE NOT NULL,
    is_active BOOLEAN DEFAULT TRUE,
    activation_date TIMESTAMPTZ,
    last_check_date TIMESTAMPTZ,
    metainfo JSONB,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

COMMENT ON TABLE license_keys IS '许可证密钥表';
COMMENT ON COLUMN license_keys.license_key IS '许可证密钥（唯一）';
COMMENT ON COLUMN license_keys.license_type IS '许可证类型：trial/basic/pro/enterprise';
COMMENT ON COLUMN license_keys.user_id IS '绑定的用户ID';
COMMENT ON COLUMN license_keys.max_users IS '最大用户数';
COMMENT ON COLUMN license_keys.max_strategies IS '最大策略数';
COMMENT ON COLUMN license_keys.valid_from IS '有效期开始';
COMMENT ON COLUMN license_keys.valid_to IS '有效期结束';
COMMENT ON COLUMN license_keys.is_active IS '是否激活';
COMMENT ON COLUMN license_keys.activation_date IS '激活时间';
COMMENT ON COLUMN license_keys.last_check_date IS '最后检查时间';

-- ------------------------------------------------------------
-- 1.2 股票基础数据模块
-- ------------------------------------------------------------

-- 股票基础信息表
CREATE TABLE stock_basic (
    ts_code VARCHAR(20) PRIMARY KEY,
    symbol VARCHAR(10) NOT NULL,
    name VARCHAR(50) NOT NULL,
    area VARCHAR(20),
    industry VARCHAR(30),
    fullname VARCHAR(100),
    enname VARCHAR(100),
    cnspell VARCHAR(50),
    market VARCHAR(20) NOT NULL,
    exchange VARCHAR(10),
    curr_type VARCHAR(10),
    list_status CHAR(1) DEFAULT 'L',
    list_date DATE NOT NULL,
    delist_date DATE,
    is_hs CHAR(1),
    act_name VARCHAR(50),
    act_ent_type VARCHAR(50),
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

COMMENT ON TABLE stock_basic IS '股票基础信息表';
COMMENT ON COLUMN stock_basic.ts_code IS 'TS唯一代码 (主键)';
COMMENT ON COLUMN stock_basic.symbol IS '股票代码 (交易所代码)';
COMMENT ON COLUMN stock_basic.name IS '股票名称';
COMMENT ON COLUMN stock_basic.area IS '地域';
COMMENT ON COLUMN stock_basic.industry IS '所属行业';
COMMENT ON COLUMN stock_basic.fullname IS '公司全称';
COMMENT ON COLUMN stock_basic.enname IS '英文全称';
COMMENT ON COLUMN stock_basic.cnspell IS '拼音缩写';
COMMENT ON COLUMN stock_basic.market IS '市场类型 (主板/创业板/科创板/CDR/北交所)';
COMMENT ON COLUMN stock_basic.exchange IS '交易所 (SSE:上交所/SZSE:深交所/BSE:北交所)';
COMMENT ON COLUMN stock_basic.curr_type IS '交易货币 (CNY/HKD/USD)';
COMMENT ON COLUMN stock_basic.list_status IS '上市状态 (L:上市/D:退市/P:暂停上市)';
COMMENT ON COLUMN stock_basic.list_date IS '上市日期';
COMMENT ON COLUMN stock_basic.delist_date IS '退市日期';
COMMENT ON COLUMN stock_basic.is_hs IS '沪深港通标的 (N:否/H:沪股通/S:深股通)';
COMMENT ON COLUMN stock_basic.act_name IS '实控人名称';
COMMENT ON COLUMN stock_basic.act_ent_type IS '实控人企业性质';

-- 创建索引优化查询性能
CREATE INDEX idx_stock_basic_symbol ON stock_basic(symbol);
CREATE INDEX idx_stock_basic_name ON stock_basic(name);
CREATE INDEX idx_stock_basic_industry ON stock_basic(industry);
CREATE INDEX idx_stock_basic_exchange ON stock_basic(exchange);
CREATE INDEX idx_stock_basic_list_status ON stock_basic(list_status);
CREATE INDEX idx_stock_basic_is_hs ON stock_basic(is_hs);

-- ST股票列表表
CREATE TABLE stock_st_list (
    id VARCHAR(36) PRIMARY KEY,
    ts_code VARCHAR(20) NOT NULL,
    name VARCHAR(50) NOT NULL,
    trade_date DATE NOT NULL,
    UNIQUE (ts_code, trade_date),
    st_type VARCHAR(10) NOT NULL,
    st_type_name VARCHAR(50) NOT NULL,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

COMMENT ON TABLE stock_st_list IS 'ST股票列表历史记录表';
COMMENT ON COLUMN stock_st_list.ts_code IS '股票TS代码';
COMMENT ON COLUMN stock_st_list.name IS '股票名称';
COMMENT ON COLUMN stock_st_list.trade_date IS '交易日期';
COMMENT ON COLUMN stock_st_list.st_type IS 'ST类型（如：ST/*ST/U等）';
COMMENT ON COLUMN stock_st_list.st_type_name IS '类型名称（如：ST特别处理/*ST退市风险警示等）';

CREATE INDEX idx_stock_st_list_ts_code ON stock_st_list(ts_code);
CREATE INDEX idx_stock_st_list_trade_date ON stock_st_list(trade_date);
CREATE INDEX idx_stock_st_list_type ON stock_st_list(st_type);

-- 上市公司基本信息表
CREATE TABLE stock_company (
    ts_code VARCHAR(20) PRIMARY KEY,
    com_name VARCHAR(100) NOT NULL,
    com_id VARCHAR(30) NOT NULL,
    exchange VARCHAR(10) NOT NULL,
    chairman VARCHAR(50),
    manager VARCHAR(50),
    secretary VARCHAR(50),
    reg_capital NUMERIC(15, 2) NOT NULL,
    setup_date DATE NOT NULL,
    province VARCHAR(20),
    city VARCHAR(20),
    introduction TEXT,
    website VARCHAR(100),
    email VARCHAR(100),
    office VARCHAR(200),
    employees INT,
    main_business TEXT,
    business_scope TEXT,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

COMMENT ON TABLE stock_company IS '上市公司基本信息表';
COMMENT ON COLUMN stock_company.ts_code IS '股票代码 (主键)';
COMMENT ON COLUMN stock_company.com_name IS '公司全称';
COMMENT ON COLUMN stock_company.com_id IS '统一社会信用代码';
COMMENT ON COLUMN stock_company.exchange IS '交易所代码 (SSE:上交所/SZSE:深交所/BSE:北交所)';
COMMENT ON COLUMN stock_company.chairman IS '法人代表';
COMMENT ON COLUMN stock_company.manager IS '总经理';
COMMENT ON COLUMN stock_company.secretary IS '董事会秘书';
COMMENT ON COLUMN stock_company.reg_capital IS '注册资本(万元)';
COMMENT ON COLUMN stock_company.setup_date IS '注册日期';
COMMENT ON COLUMN stock_company.province IS '所在省份';
COMMENT ON COLUMN stock_company.city IS '所在城市';
COMMENT ON COLUMN stock_company.introduction IS '公司介绍';
COMMENT ON COLUMN stock_company.website IS '公司主页';
COMMENT ON COLUMN stock_company.email IS '电子邮件';
COMMENT ON COLUMN stock_company.office IS '办公室地址';
COMMENT ON COLUMN stock_company.employees IS '员工人数';
COMMENT ON COLUMN stock_company.main_business IS '主要业务及产品';
COMMENT ON COLUMN stock_company.business_scope IS '经营范围';

CREATE INDEX idx_stock_company_com_name ON stock_company(com_name);
CREATE INDEX idx_stock_company_exchange ON stock_company(exchange);
CREATE INDEX idx_stock_company_province ON stock_company(province);
CREATE INDEX idx_stock_company_city ON stock_company(city);
CREATE INDEX idx_stock_company_setup_date ON stock_company(setup_date);

-- 上市公司管理层表
CREATE TABLE stk_managers (
    id VARCHAR(36) PRIMARY KEY,
    ts_code VARCHAR(20) NOT NULL,
    ann_date DATE,
    name VARCHAR(50) NOT NULL,
    gender CHAR(1),
    lev VARCHAR(20),
    title VARCHAR(100),
    edu VARCHAR(20),
    national VARCHAR(20),
    birthday VARCHAR(10),
    begin_date VARCHAR(10),
    end_date VARCHAR(10),
    resume TEXT,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (ts_code, ann_date, name, title)
);

COMMENT ON TABLE stk_managers IS '上市公司管理层信息表';
COMMENT ON COLUMN stk_managers.ts_code IS 'TS股票代码';
COMMENT ON COLUMN stk_managers.ann_date IS '公告日期';
COMMENT ON COLUMN stk_managers.name IS '姓名';
COMMENT ON COLUMN stk_managers.gender IS '性别 (M:男/F:女)';
COMMENT ON COLUMN stk_managers.lev IS '岗位类别 (董事会/监事会/高管)';
COMMENT ON COLUMN stk_managers.title IS '具体岗位 (董事长/总经理等)';
COMMENT ON COLUMN stk_managers.edu IS '学历 (博士/硕士/本科等)';
COMMENT ON COLUMN stk_managers.national IS '国籍';
COMMENT ON COLUMN stk_managers.birthday IS '出生年月';
COMMENT ON COLUMN stk_managers.begin_date IS '上任日期';
COMMENT ON COLUMN stk_managers.end_date IS '离任日期';
COMMENT ON COLUMN stk_managers.resume IS '个人简历';

CREATE INDEX idx_stk_managers_ts_code ON stk_managers(ts_code);
CREATE INDEX idx_stk_managers_ann_date ON stk_managers(ann_date);
CREATE INDEX idx_stk_managers_name ON stk_managers(name);
CREATE INDEX idx_stk_managers_title ON stk_managers(title);
CREATE INDEX idx_stk_managers_begin_date ON stk_managers(begin_date);
CREATE INDEX idx_stk_managers_end_date ON stk_managers(end_date);

-- 上市公司管理层薪酬和持股信息
CREATE TABLE stk_rewards (
    id VARCHAR(36) PRIMARY KEY,
    ts_code VARCHAR(20) NOT NULL,
    ann_date DATE,
    end_date DATE,
    name VARCHAR(50) NOT NULL,
    title VARCHAR(100),
    reward NUMERIC(18, 2),
    hold_vol BIGINT,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (ts_code, ann_date, end_date, name, title)
);
CREATE INDEX IF NOT EXISTS idx_stk_rewards_ts_code ON stk_rewards(ts_code);

COMMENT ON TABLE stk_rewards IS '上市公司管理层薪酬与持股明细表';
COMMENT ON COLUMN stk_rewards.ts_code IS 'TS股票代码';
COMMENT ON COLUMN stk_rewards.ann_date IS '公告发布日期';
COMMENT ON COLUMN stk_rewards.end_date IS '报告期截止日期';
COMMENT ON COLUMN stk_rewards.name IS '管理层成员姓名';
COMMENT ON COLUMN stk_rewards.title IS '担任职务';
COMMENT ON COLUMN stk_rewards.reward IS '年度税前报酬（元）';
COMMENT ON COLUMN stk_rewards.hold_vol IS '期末直接持股数（股）';

-- ------------------------------------------------------------
-- 宏观经济数据表
-- ------------------------------------------------------------

-- CPI 居民消费价格指数
CREATE TABLE macro_cpi (
    id VARCHAR(36) PRIMARY KEY DEFAULT gen_random_uuid(),
    month VARCHAR(6) NOT NULL,
    nt_val NUMERIC(10, 4),
    nt_yoy NUMERIC(10, 4),
    nt_mom NUMERIC(10, 4),
    nt_accu NUMERIC(10, 4),
    town_val NUMERIC(10, 4),
    town_yoy NUMERIC(10, 4),
    town_mom NUMERIC(10, 4),
    town_accu NUMERIC(10, 4),
    cnt_val NUMERIC(10, 4),
    cnt_yoy NUMERIC(10, 4),
    cnt_mom NUMERIC(10, 4),
    cnt_accu NUMERIC(10, 4),
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(month)
);
COMMENT ON TABLE macro_cpi IS 'CPI居民消费价格指数月度数据';
COMMENT ON COLUMN macro_cpi.month IS '月份（YYYYMM）';
COMMENT ON COLUMN macro_cpi.nt_val IS '全国当月值';
COMMENT ON COLUMN macro_cpi.nt_yoy IS '全国同比(%)';
COMMENT ON COLUMN macro_cpi.nt_mom IS '全国环比(%)';

-- PPI 工业生产者出厂价格指数
CREATE TABLE macro_ppi (
    id VARCHAR(36) PRIMARY KEY DEFAULT gen_random_uuid(),
    month VARCHAR(6) NOT NULL UNIQUE,
    ppi_yoy NUMERIC(10,4), ppi_mom NUMERIC(10,4), ppi_accu NUMERIC(10,4),
    ppi_mp_yoy NUMERIC(10,4), ppi_mp_mom NUMERIC(10,4), ppi_mp_accu NUMERIC(10,4),
    ppi_mp_qm_yoy NUMERIC(10,4), ppi_mp_qm_mom NUMERIC(10,4), ppi_mp_qm_accu NUMERIC(10,4),
    ppi_mp_rm_yoy NUMERIC(10,4), ppi_mp_rm_mom NUMERIC(10,4), ppi_mp_rm_accu NUMERIC(10,4),
    ppi_mp_p_yoy NUMERIC(10,4), ppi_mp_p_mom NUMERIC(10,4), ppi_mp_p_accu NUMERIC(10,4),
    ppi_cg_yoy NUMERIC(10,4), ppi_cg_mom NUMERIC(10,4), ppi_cg_accu NUMERIC(10,4),
    ppi_cg_f_yoy NUMERIC(10,4), ppi_cg_f_mom NUMERIC(10,4), ppi_cg_f_accu NUMERIC(10,4),
    ppi_cg_c_yoy NUMERIC(10,4), ppi_cg_c_mom NUMERIC(10,4), ppi_cg_c_accu NUMERIC(10,4),
    ppi_cg_adu_yoy NUMERIC(10,4), ppi_cg_adu_mom NUMERIC(10,4), ppi_cg_adu_accu NUMERIC(10,4),
    ppi_cg_dcg_yoy NUMERIC(10,4), ppi_cg_dcg_mom NUMERIC(10,4), ppi_cg_dcg_accu NUMERIC(10,4),
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);
COMMENT ON TABLE macro_ppi IS 'PPI工业生产者出厂价格指数（对齐 Tushare cn_ppi）';
COMMENT ON COLUMN macro_ppi.month IS '月份YYYYMM';

-- GDP 国内生产总值
CREATE TABLE macro_gdp (
    id VARCHAR(36) PRIMARY KEY DEFAULT gen_random_uuid(),
    quarter VARCHAR(6) NOT NULL,
    gdp NUMERIC(18, 4),
    gdp_yoy NUMERIC(10, 4),
    pi NUMERIC(18, 4),
    pi_yoy NUMERIC(10, 4),
    si NUMERIC(18, 4),
    si_yoy NUMERIC(10, 4),
    ti NUMERIC(18, 4),
    ti_yoy NUMERIC(10, 4),
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(quarter)
);
COMMENT ON TABLE macro_gdp IS 'GDP国内生产总值季度数据';
COMMENT ON COLUMN macro_gdp.quarter IS '季度（YYYYQ1~YYYYQ4）';
COMMENT ON COLUMN macro_gdp.gdp IS 'GDP总额（亿元）';
COMMENT ON COLUMN macro_gdp.pi IS '第一产业增加值';
COMMENT ON COLUMN macro_gdp.pi_yoy IS '第一产业同比(%)';
COMMENT ON COLUMN macro_gdp.si IS '第二产业增加值';
COMMENT ON COLUMN macro_gdp.si_yoy IS '第二产业同比(%)';
COMMENT ON COLUMN macro_gdp.ti IS '第三产业增加值';
COMMENT ON COLUMN macro_gdp.ti_yoy IS '第三产业同比(%)';

-- ------------------------------------------------------------
-- 1.3 账户相关表
-- ------------------------------------------------------------

-- 账户信息表
CREATE TABLE accounts (
    id VARCHAR(36) PRIMARY KEY,
    account_number VARCHAR(50) NOT NULL UNIQUE,
    account_name VARCHAR(100) NOT NULL,
    user_id VARCHAR(36) NOT NULL REFERENCES sys_users(id),
    account_type VARCHAR(20) NOT NULL DEFAULT 'cash',
    broker VARCHAR(50),
    broker_account_id VARCHAR(50) UNIQUE,
    status VARCHAR(20) DEFAULT 'active',
    status_reason TEXT,
    is_deleted INT DEFAULT 0,
    total_balance NUMERIC(16, 4) NOT NULL DEFAULT 0,
    available_balance NUMERIC(16, 4) NOT NULL DEFAULT 0,
    frozen_balance NUMERIC(16, 4) NOT NULL DEFAULT 0,
    market_value NUMERIC(16, 4) NOT NULL DEFAULT 0,
    initial_balance NUMERIC(16, 4) NOT NULL DEFAULT 0,
    credit_line NUMERIC(16, 4) DEFAULT 0,
    last_trade_date DATE,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

COMMENT ON TABLE accounts IS '账户信息主表';
COMMENT ON COLUMN accounts.id IS '账户ID（主键）';
COMMENT ON COLUMN accounts.account_number IS '内部账户号（唯一）';
COMMENT ON COLUMN accounts.account_name IS '账户名称';
COMMENT ON COLUMN accounts.user_id IS '所属用户ID';
COMMENT ON COLUMN accounts.account_type IS '账户类型：cash-现金账户, margin-融资融券账户, simulation-模拟账户';
COMMENT ON COLUMN accounts.broker IS '券商名称';
COMMENT ON COLUMN accounts.broker_account_id IS '券商账户ID（外部系统关联）';
COMMENT ON COLUMN accounts.status IS '账户状态：active-激活, frozen-冻结, closed-关闭';
COMMENT ON COLUMN accounts.status_reason IS '状态变更原因';
COMMENT ON COLUMN accounts.is_deleted IS '软删除标记（0-正常，1-删除）';
COMMENT ON COLUMN accounts.total_balance IS '总资产（现金+持仓市值）';
COMMENT ON COLUMN accounts.available_balance IS '可用资金';
COMMENT ON COLUMN accounts.frozen_balance IS '冻结资金（挂单冻结等）';
COMMENT ON COLUMN accounts.market_value IS '持仓总市值';
COMMENT ON COLUMN accounts.initial_balance IS '初始资金';
COMMENT ON COLUMN accounts.credit_line IS '授信额度（信用账户专用）';
COMMENT ON COLUMN accounts.last_trade_date IS '最后交易日';

CREATE INDEX idx_accounts_user_id ON accounts(user_id);
CREATE INDEX idx_accounts_account_number ON accounts(account_number);
CREATE INDEX idx_accounts_broker_account_id ON accounts(broker_account_id);
CREATE INDEX idx_accounts_status ON accounts(status);

-- 账户流水表
CREATE TABLE account_transactions (
    id VARCHAR(36) PRIMARY KEY,
    account_id VARCHAR(36) NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    transaction_type VARCHAR(50) NOT NULL,
    transaction_date TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    amount NUMERIC(16, 4) NOT NULL,
    balance_before NUMERIC(16, 4) NOT NULL,
    balance_after NUMERIC(16, 4) NOT NULL,
    description TEXT,
    reference_id VARCHAR(100),
    reference_type VARCHAR(50),
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

COMMENT ON TABLE account_transactions IS '账户流水表';
COMMENT ON COLUMN account_transactions.account_id IS '账户ID';
COMMENT ON COLUMN account_transactions.transaction_type IS '交易类型：deposit/withdrawal/trade/fee/dividend';
COMMENT ON COLUMN account_transactions.transaction_date IS '交易时间';
COMMENT ON COLUMN account_transactions.amount IS '交易金额';
COMMENT ON COLUMN account_transactions.balance_before IS '交易前余额';
COMMENT ON COLUMN account_transactions.balance_after IS '交易后余额';
COMMENT ON COLUMN account_transactions.description IS '描述';
COMMENT ON COLUMN account_transactions.reference_id IS '关联ID（如订单ID）';
COMMENT ON COLUMN account_transactions.reference_type IS '关联类型';

CREATE INDEX idx_account_transactions_account_id ON account_transactions(account_id);
CREATE INDEX idx_account_transactions_date ON account_transactions(transaction_date DESC);
CREATE INDEX idx_account_transactions_type ON account_transactions(transaction_type);

-- 账户对账单表
CREATE TABLE account_statements (
    id VARCHAR(36) PRIMARY KEY,
    account_id VARCHAR(36) NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    statement_date DATE NOT NULL,
    statement_period VARCHAR(20) NOT NULL,
    opening_balance NUMERIC(16, 4) NOT NULL,
    closing_balance NUMERIC(16, 4) NOT NULL,
    total_deposits NUMERIC(16, 4) DEFAULT 0,
    total_withdrawals NUMERIC(16, 4) DEFAULT 0,
    total_trades NUMERIC(16, 4) DEFAULT 0,
    total_fees NUMERIC(16, 4) DEFAULT 0,
    statement_data JSONB,
    generated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

COMMENT ON TABLE account_statements IS '账户对账单表';
COMMENT ON COLUMN account_statements.account_id IS '账户ID';
COMMENT ON COLUMN account_statements.statement_date IS '对账日期';
COMMENT ON COLUMN account_statements.statement_period IS '对账周期：daily/weekly/monthly';
COMMENT ON COLUMN account_statements.opening_balance IS '期初余额';
COMMENT ON COLUMN account_statements.closing_balance IS '期末余额';
COMMENT ON COLUMN account_statements.total_deposits IS '总存款额';
COMMENT ON COLUMN account_statements.total_withdrawals IS '总取款额';
COMMENT ON COLUMN account_statements.total_trades IS '总交易额';
COMMENT ON COLUMN account_statements.total_fees IS '总费用';
COMMENT ON COLUMN account_statements.statement_data IS '对账明细数据（JSON格式）';

CREATE INDEX idx_account_statements_account_date ON account_statements(account_id, statement_date DESC);

-- 资金流水表
CREATE TABLE cash_flows (
    id VARCHAR(36) PRIMARY KEY,
    user_id VARCHAR(36) NOT NULL REFERENCES sys_users(id),
    flow_type VARCHAR(50) NOT NULL,
    flow_date TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    amount NUMERIC(16, 4) NOT NULL,
    currency VARCHAR(10) DEFAULT 'CNY',
    status VARCHAR(20) DEFAULT 'completed',
    description TEXT,
    reference_id VARCHAR(100),
    reference_type VARCHAR(50),
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

COMMENT ON TABLE cash_flows IS '资金流水表';
COMMENT ON COLUMN cash_flows.user_id IS '用户ID';
COMMENT ON COLUMN cash_flows.flow_type IS '流水类型：deposit/withdrawal/transfer/dividend/fee';
COMMENT ON COLUMN cash_flows.flow_date IS '流水日期';
COMMENT ON COLUMN cash_flows.amount IS '金额';
COMMENT ON COLUMN cash_flows.currency IS '币种';
COMMENT ON COLUMN cash_flows.status IS '状态：pending/completed/failed';
COMMENT ON COLUMN cash_flows.description IS '描述';
COMMENT ON COLUMN cash_flows.reference_id IS '关联ID';
COMMENT ON COLUMN cash_flows.reference_type IS '关联类型';

CREATE INDEX idx_cash_flows_user_id ON cash_flows(user_id);
CREATE INDEX idx_cash_flows_date ON cash_flows(flow_date DESC);

-- 账户审计日志表
CREATE TABLE account_audit_logs (
    id VARCHAR(36) PRIMARY KEY,
    account_id VARCHAR(36) NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    audit_type VARCHAR(50) NOT NULL,
    audit_date TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    auditor_id VARCHAR(36) REFERENCES sys_users(id),
    audit_action VARCHAR(100) NOT NULL,
    audit_details JSONB,
    audit_result VARCHAR(20) DEFAULT 'passed',
    remarks TEXT,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

COMMENT ON TABLE account_audit_logs IS '账户审计日志表';
COMMENT ON COLUMN account_audit_logs.account_id IS '账户ID';
COMMENT ON COLUMN account_audit_logs.audit_type IS '审计类型：daily/monthly/yearly/special';
COMMENT ON COLUMN account_audit_logs.audit_date IS '审计日期';
COMMENT ON COLUMN account_audit_logs.auditor_id IS '审计人ID';
COMMENT ON COLUMN account_audit_logs.audit_action IS '审计操作';
COMMENT ON COLUMN account_audit_logs.audit_details IS '审计详情（JSON格式）';
COMMENT ON COLUMN account_audit_logs.audit_result IS '审计结果：passed/failed';
COMMENT ON COLUMN account_audit_logs.remarks IS '备注';

CREATE INDEX idx_account_audit_logs_account_id ON account_audit_logs(account_id);
CREATE INDEX idx_account_audit_logs_date ON account_audit_logs(audit_date DESC);

-- ------------------------------------------------------------
-- 1.4 策略管理模块
-- ------------------------------------------------------------

-- 策略版本管理表
-- ⚠️ 2026-09-19：**必须先于 `strategies` 创建**（循环依赖，见下方 ALTER 注释）。
--    此处 `strategy_id` **故意不带 FK** —— 对 `strategies(id)` 的约束在
--    `strategies` 建好之后由 `ALTER TABLE` 补上。
CREATE TABLE strategy_versions (
    id VARCHAR(36) PRIMARY KEY,
    strategy_id VARCHAR(36) NOT NULL,
    version_number VARCHAR(20) NOT NULL,
    version_name VARCHAR(100),
    description TEXT,
    code_content TEXT NOT NULL,
    parameters JSONB NOT NULL DEFAULT '{}'::JSONB,
    is_current BOOLEAN DEFAULT FALSE,
    created_by VARCHAR(36) REFERENCES sys_users(id),
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (strategy_id, version_number)
);

COMMENT ON TABLE strategy_versions IS '策略版本管理表';
COMMENT ON COLUMN strategy_versions.strategy_id IS '策略ID';
COMMENT ON COLUMN strategy_versions.version_number IS '版本号（如1.0.0）';
COMMENT ON COLUMN strategy_versions.version_name IS '版本名称';
COMMENT ON COLUMN strategy_versions.description IS '版本描述';
COMMENT ON COLUMN strategy_versions.code_content IS '策略代码内容';
COMMENT ON COLUMN strategy_versions.parameters IS '版本参数（JSON格式）';
COMMENT ON COLUMN strategy_versions.is_current IS '是否为当前版本';
COMMENT ON COLUMN strategy_versions.created_by IS '创建人ID';

CREATE INDEX idx_strategy_versions_strategy_id ON strategy_versions(strategy_id);
CREATE INDEX idx_strategy_versions_current ON strategy_versions(is_current) WHERE is_current = TRUE;

-- 策略实例表
CREATE TABLE strategies (
    id VARCHAR(36) PRIMARY KEY,
    name VARCHAR(100) NOT NULL,
    user_id VARCHAR(36) NOT NULL REFERENCES sys_users(id),
    description TEXT,
    class_name VARCHAR(100) NOT NULL,
    module_path VARCHAR(200) NOT NULL,
    strategy_type VARCHAR(50),
    code TEXT,
    status VARCHAR(20) DEFAULT 'draft' CHECK (status IN ('draft', 'backtested', 'running', 'paused', 'stopped', 'error')),  -- v3.3: +backtested
    run_mode VARCHAR(20) DEFAULT 'backtest' CHECK (run_mode IN ('backtest', 'live', 'paper')),
    execution_mode VARCHAR(20) CHECK (execution_mode IN ('semi_auto', 'full_auto')),
    account_id VARCHAR(36) REFERENCES accounts(id),
    -- ⚠️ 2026-09-19 移除 `strategy_version_id`：本列**只有本脚本有** ——
    --    现有库（dev）无此列，ORM `Strategy` 模型（business_models.py）亦无此字段
    --    （`strategy_version_id` 只存在于 `StrategyRun` / `Signal` / `BacktestTask` 三处）。
    --    属「写进 DDL 但从未落地、也从未被使用」的臆测列 → 按 dev 口径移除。
    --    若日后要做「策略版本绑定」（见回测框架可靠性报告 §五-1），
    --    再连同 ORM 字段一并加回。
    allocated_capital NUMERIC(16,4) DEFAULT 0,
    template_id VARCHAR(36),  -- ⚠️ 对 strategy_templates 的 FK 在 strategy_templates 建好后由 ALTER 补（前向引用）
    promoted_from_scenario_id VARCHAR(36),  -- v3.3: 从场景晋升而来  -- v3.0: 关联模板
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

-- ⚠️ 2026-09-19 补：`strategies` 与 `strategy_versions` **循环引用**，
--    故 strategy_versions 先建（不带 FK），此处把对 strategies 的 FK 补上。
ALTER TABLE strategy_versions
    ADD CONSTRAINT strategy_versions_strategy_id_fkey
    FOREIGN KEY (strategy_id) REFERENCES strategies(id) ON DELETE CASCADE;

CREATE INDEX IF NOT EXISTS idx_strategies_template_id ON strategies(template_id);

COMMENT ON TABLE strategies IS '策略实例表';
COMMENT ON COLUMN strategies.template_id IS '关联的策略模板ID（v3.0重构，可空兼容旧数据）';
COMMENT ON COLUMN strategies.promoted_from_scenario_id IS 'v3.3: 从哪个场景晋升而来';
COMMENT ON COLUMN strategies.id IS '策略唯一标识（建议使用UUID）';
COMMENT ON COLUMN strategies.name IS '策略名称';
COMMENT ON COLUMN strategies.user_id IS '策略创建者用户ID';
COMMENT ON COLUMN strategies.description IS '策略详细描述';
COMMENT ON COLUMN strategies.class_name IS '策略类名（Python类名）';
COMMENT ON COLUMN strategies.module_path IS '策略文件路径（相对路径）';
COMMENT ON COLUMN strategies.strategy_type IS '策略类型：cta/alpha/ml/dl等';
COMMENT ON COLUMN strategies.code IS '策略代码';
COMMENT ON COLUMN strategies.status IS '策略状态：draft-草稿, running-运行中, paused-已暂停, stopped-已停止, error-异常';
COMMENT ON COLUMN strategies.account_id IS '绑定的交易账户ID（实盘启动时指定）';
COMMENT ON COLUMN strategies.allocated_capital IS '分配资金额度（实盘启动时指定，≤账户可用余额）';

-- 策略运行记录表
CREATE TABLE strategy_runs (
    id VARCHAR(36) PRIMARY KEY,
    strategy_id VARCHAR(36) NOT NULL REFERENCES strategies(id) ON DELETE CASCADE,
    started_at TIMESTAMPTZ NOT NULL,
    stopped_at TIMESTAMPTZ,
    status VARCHAR(20) NOT NULL,
    run_mode VARCHAR(20) DEFAULT 'backtest' CHECK (run_mode IN ('backtest', 'live', 'paper')),
    execution_mode VARCHAR(20) CHECK (execution_mode IN ('semi_auto', 'full_auto')),
    account_id VARCHAR(36) REFERENCES accounts(id),
    allocated_capital NUMERIC(16,4) DEFAULT 0,
    log_path TEXT,
    state_snapshot JSONB,
    -- ⚠️ 2026-09-19 修复：本列原被**重复声明 3 次**（两行 v3.3 FK + 一行 v3.1），
    --    导致建表报 `字段 "strategy_version_id" 被指定多次`。保留带 FK 的一条；
    --    约束名对齐现有库（`fk_strategy_runs_version`）。
    --    用途：v3.1/v3.3 —— 本次运行使用的策略版本ID，用于溯源。
    strategy_version_id VARCHAR(36) CONSTRAINT fk_strategy_runs_version
        REFERENCES strategy_versions(id) ON DELETE SET NULL,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

COMMENT ON COLUMN strategy_runs.account_id IS '启动时绑定的账户ID';
COMMENT ON COLUMN strategy_runs.allocated_capital IS '启动时分配的资金额度';
COMMENT ON COLUMN strategy_runs.state_snapshot IS '策略状态快照（含心跳/持仓/数据日期）';
COMMENT ON COLUMN strategy_runs.strategy_version_id IS 'v3.1: 本次运行使用的策略版本ID，用于溯源';

COMMENT ON TABLE strategy_runs IS '策略运行历史记录表';
COMMENT ON COLUMN strategy_runs.strategy_id IS '外键，关联策略ID';
COMMENT ON COLUMN strategy_runs.started_at IS '策略启动时间';
COMMENT ON COLUMN strategy_runs.stopped_at IS '策略停止时间';
COMMENT ON COLUMN strategy_runs.status IS '运行结果状态：completed, stopped, error';
COMMENT ON COLUMN strategy_runs.log_path IS '运行时关联的实盘决策日志绝对路径（启动时从日志 handler 解析；该文件按月轮转，历史片段取 logs/archive/decisions/YYYY-MM.log.gz；解析不到为 NULL）';

-- 策略版本管理表
-- ⚠️ 2026-09-19 移到了 `strategies` **之前**创建（见「1.4 策略管理模块」开头）。
--    原因：`strategies.strategy_version_id` 引用 `strategy_versions(id)`，
--    而 `strategy_versions.strategy_id` 又引用 `strategies(id)` —— **互相引用（循环依赖）**，
--    谁先建都报「关系不存在」。故 strategy_versions 先建且**不带对 strategies 的 FK**，
--    待 strategies 建好后再用 ALTER 补上。

-- 策略模板表
CREATE TABLE strategy_templates (
    id VARCHAR(36) PRIMARY KEY,
    template_name VARCHAR(100) NOT NULL,
    template_type VARCHAR(50) NOT NULL,
    description TEXT,
    code_template TEXT NOT NULL,
    default_parameters JSONB NOT NULL DEFAULT '{}'::JSONB,
    category VARCHAR(50),
    is_public BOOLEAN DEFAULT TRUE,
    is_builtin BOOLEAN DEFAULT FALSE,                                           -- v3.0: 内置模板标记
    -- ⚠️ 2026-09-19 对齐 dev：去掉了自引用 FK
    --    （本脚本原为 `REFERENCES strategy_templates(id)`；dev 无此外键）
    source_template_id VARCHAR(36),                                             -- v3.0: fork来源
    created_by VARCHAR(36) REFERENCES sys_users(id),
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

-- ⚠️ 2026-09-19 补：`strategies.template_id` 引用本表，而本表在第 760+ 行才创建
--    （`strategies` 在第 680+ 行）→ **前向引用**。故 strategies 侧不带 FK，
--    在此处补上。
ALTER TABLE strategies
    ADD CONSTRAINT fk_strategies_template
    FOREIGN KEY (template_id) REFERENCES strategy_templates(id) ON DELETE SET NULL;

CREATE INDEX IF NOT EXISTS idx_strategy_templates_is_builtin ON strategy_templates(is_builtin);
-- 防止重复内置模板（每个模板名只有一个内置版本）
CREATE UNIQUE INDEX IF NOT EXISTS uq_builtin_template_name ON strategy_templates(template_name) WHERE is_builtin = TRUE;

COMMENT ON TABLE strategy_templates IS '策略模板表';
COMMENT ON COLUMN strategy_templates.is_builtin IS 'v3.0: 是否为内置模板（不可删除、不可编辑）';
COMMENT ON COLUMN strategy_templates.source_template_id IS 'v3.0: fork来源模板ID（链式追溯）';
COMMENT ON COLUMN strategy_templates.template_name IS '模板名称';
COMMENT ON COLUMN strategy_templates.template_type IS '模板类型：alpha/cta/ai/custom';
COMMENT ON COLUMN strategy_templates.description IS '模板描述';
COMMENT ON COLUMN strategy_templates.code_template IS '代码模板';
COMMENT ON COLUMN strategy_templates.default_parameters IS '默认参数（JSON格式）';
COMMENT ON COLUMN strategy_templates.category IS '分类';
COMMENT ON COLUMN strategy_templates.is_public IS '是否公开';
COMMENT ON COLUMN strategy_templates.created_by IS '创建人ID';

CREATE INDEX idx_strategy_templates_type ON strategy_templates(template_type);
CREATE INDEX idx_strategy_templates_category ON strategy_templates(category);

-- 策略参数配置表
CREATE TABLE strategy_parameters (
    id VARCHAR(36) PRIMARY KEY,
    strategy_id VARCHAR(36) NOT NULL REFERENCES strategies(id) ON DELETE CASCADE,
    param_name VARCHAR(100) NOT NULL,
    param_type VARCHAR(50) NOT NULL,
    param_value JSONB NOT NULL,
    description TEXT,
    is_required BOOLEAN DEFAULT TRUE,
    validation_rules JSONB,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (strategy_id, param_name)
);

COMMENT ON TABLE strategy_parameters IS '策略参数配置表';
COMMENT ON COLUMN strategy_parameters.strategy_id IS '策略ID';
COMMENT ON COLUMN strategy_parameters.param_name IS '参数名称';
COMMENT ON COLUMN strategy_parameters.param_type IS '参数类型：int/float/string/bool/list/dict';
COMMENT ON COLUMN strategy_parameters.param_value IS '参数值（JSON格式）';
COMMENT ON COLUMN strategy_parameters.description IS '参数描述';
COMMENT ON COLUMN strategy_parameters.is_required IS '是否必填';
COMMENT ON COLUMN strategy_parameters.validation_rules IS '验证规则（JSON格式）';

CREATE INDEX IF NOT EXISTS idx_strategy_parameters_strategy_id ON strategy_parameters(strategy_id);

-- 策略组合关联表
CREATE TABLE portfolio_strategies (
    id VARCHAR(36) PRIMARY KEY,
    portfolio_id VARCHAR(36) NOT NULL,
    strategy_id VARCHAR(36) NOT NULL REFERENCES strategies(id) ON DELETE CASCADE,
    weight NUMERIC(5,4) NOT NULL DEFAULT 0.0,
    allocation NUMERIC(16,4),
    is_active BOOLEAN DEFAULT TRUE,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (portfolio_id, strategy_id)
);

COMMENT ON TABLE portfolio_strategies IS '策略组合关联表';
COMMENT ON COLUMN portfolio_strategies.portfolio_id IS '组合ID';
COMMENT ON COLUMN portfolio_strategies.strategy_id IS '策略ID';
COMMENT ON COLUMN portfolio_strategies.weight IS '权重（0-1）';
COMMENT ON COLUMN portfolio_strategies.allocation IS '分配资金';
COMMENT ON COLUMN portfolio_strategies.is_active IS '是否激活';

CREATE INDEX idx_portfolio_strategies_portfolio_id ON portfolio_strategies(portfolio_id);
CREATE INDEX IF NOT EXISTS idx_portfolio_strategies_strategy_id ON portfolio_strategies(strategy_id);

-- ------------------------------------------------------------
-- 1.5 交易管理模块
-- ------------------------------------------------------------

-- 订单表
CREATE TABLE orders (
    order_id VARCHAR(36) PRIMARY KEY,
    user_id VARCHAR(36) NOT NULL REFERENCES sys_users(id),
    account_id VARCHAR(36) NOT NULL REFERENCES accounts(id),
    strategy_id VARCHAR(36) REFERENCES strategies(id),
    signal_id VARCHAR(36),
    ts_code VARCHAR(12) NOT NULL,
    order_type VARCHAR(10) NOT NULL CHECK (order_type IN ('limit', 'market', 'stop')),
    direction VARCHAR(10) NOT NULL CHECK (direction IN ('buy', 'sell', 'short', 'cover')),  -- v2.4: 扩展支持做空/平仓
    price NUMERIC(10, 4),
    volume INT NOT NULL,
    filled_volume INT DEFAULT 0,
    filled_amount NUMERIC(16, 4) DEFAULT 0,
    avg_price NUMERIC(10, 4),
    status VARCHAR(20) DEFAULT 'submitted' CHECK (status IN ('submitted', 'partial_filled', 'filled', 'cancelled', 'rejected')),
    submitted_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    filled_at TIMESTAMPTZ,
    cancelled_at TIMESTAMPTZ,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

COMMENT ON TABLE orders IS '委托订单表';
COMMENT ON COLUMN orders.order_id IS '订单唯一ID（平台内部生成）';
COMMENT ON COLUMN orders.user_id IS '下单用户ID';
COMMENT ON COLUMN orders.account_id IS '账户ID';
COMMENT ON COLUMN orders.strategy_id IS '关联策略ID（若为策略下单）';
COMMENT ON COLUMN orders.signal_id IS '关联信号ID（手动录入时选填）';
COMMENT ON COLUMN orders.ts_code IS '股票代码';
COMMENT ON COLUMN orders.order_type IS '订单类型：limit-限价单, market-市价单, stop-止损单';
COMMENT ON COLUMN orders.direction IS '交易方向：buy-买入, sell-卖出';
COMMENT ON COLUMN orders.price IS '委托价格（对于市价单，此字段为NULL）';
COMMENT ON COLUMN orders.volume IS '委托数量（单位：股）';
COMMENT ON COLUMN orders.filled_volume IS '已成交数量';
COMMENT ON COLUMN orders.filled_amount IS '已成交金额';
COMMENT ON COLUMN orders.avg_price IS '成交均价';
COMMENT ON COLUMN orders.status IS '订单状态：submitted-已报, partial_filled-部成, filled-已成, cancelled-已撤, rejected-废单';
COMMENT ON COLUMN orders.submitted_at IS '订单提交时间';
COMMENT ON COLUMN orders.filled_at IS '成交时间';
COMMENT ON COLUMN orders.cancelled_at IS '订单撤销时间（如果被撤销）';

-- 成交记录表
CREATE TABLE trades (
    trade_id VARCHAR(36) PRIMARY KEY,
    order_id VARCHAR(36) NOT NULL REFERENCES orders(order_id),
    ts_code VARCHAR(12) NOT NULL,
    price NUMERIC(10, 4) NOT NULL,
    volume INT NOT NULL,
    trade_time TIMESTAMPTZ NOT NULL,
    commission NUMERIC(10, 4) NOT NULL,
    tax NUMERIC(10, 4) NOT NULL,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

COMMENT ON TABLE trades IS '成交记录表';
COMMENT ON COLUMN trades.trade_id IS '成交记录唯一ID（通常来自券商接口）';
COMMENT ON COLUMN trades.order_id IS '外键，关联订单ID';
COMMENT ON COLUMN trades.ts_code IS '股票代码';
COMMENT ON COLUMN trades.price IS '成交价格';
COMMENT ON COLUMN trades.volume IS '成交数量（单位：股）';
COMMENT ON COLUMN trades.trade_time IS '成交发生时间';
COMMENT ON COLUMN trades.commission IS '交易佣金';
COMMENT ON COLUMN trades.tax IS '印花税';

-- 持仓表
CREATE TABLE positions (
    id VARCHAR(36) PRIMARY KEY,
    user_id VARCHAR(36) NOT NULL REFERENCES sys_users(id),
    account_id VARCHAR(36) NOT NULL REFERENCES accounts(id),
    strategy_id VARCHAR(36),
    ts_code VARCHAR(12) NOT NULL,
    volume INT NOT NULL DEFAULT 0,
    available_volume INT NOT NULL DEFAULT 0,
    frozen_volume INT NOT NULL DEFAULT 0,
    cost_price NUMERIC(10, 4) NOT NULL,
    market_value NUMERIC(16, 4) NOT NULL DEFAULT 0,
    last_price NUMERIC(10, 4),
    pnl NUMERIC(16, 4) DEFAULT 0,
    pnl_rate NUMERIC(10, 6) DEFAULT 0,
    last_update TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (account_id, ts_code, strategy_id)
);

COMMENT ON TABLE positions IS '用户持仓表（按策略维度隔离）';
COMMENT ON COLUMN positions.user_id IS '用户ID';
COMMENT ON COLUMN positions.account_id IS '账户ID';
COMMENT ON COLUMN positions.strategy_id IS '策略ID（多策略同票隔离）';
COMMENT ON COLUMN positions.ts_code IS '股票代码';
COMMENT ON COLUMN positions.volume IS '持仓总数量';
COMMENT ON COLUMN positions.available_volume IS '可用数量（考虑T+1交易制度）';
COMMENT ON COLUMN positions.frozen_volume IS '冻结数量';
COMMENT ON COLUMN positions.cost_price IS '平均持仓成本价';
COMMENT ON COLUMN positions.market_value IS '当前市值（动态更新）';
COMMENT ON COLUMN positions.last_price IS '最新价格';
COMMENT ON COLUMN positions.pnl IS '持仓盈亏';
COMMENT ON COLUMN positions.pnl_rate IS '持仓盈亏率';
COMMENT ON COLUMN positions.last_update IS '最后更新时间';


-- 交易指令表
CREATE TABLE trade_instructions (
    id VARCHAR(36) PRIMARY KEY,
    instruction_id VARCHAR(36) NOT NULL UNIQUE,
    user_id VARCHAR(36) NOT NULL REFERENCES sys_users(id),
    strategy_id VARCHAR(36) REFERENCES strategies(id),
    instruction_type VARCHAR(50) NOT NULL,
    status VARCHAR(20) DEFAULT 'pending' CHECK (status IN ('pending', 'executing', 'completed', 'failed', 'cancelled')),
    parameters JSONB NOT NULL,
    execution_result JSONB,
    error_message TEXT,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    executed_at TIMESTAMPTZ
);

COMMENT ON TABLE trade_instructions IS '交易指令表';
COMMENT ON COLUMN trade_instructions.instruction_id IS '指令ID（UUID）';
COMMENT ON COLUMN trade_instructions.user_id IS '用户ID';
COMMENT ON COLUMN trade_instructions.strategy_id IS '策略ID';
COMMENT ON COLUMN trade_instructions.instruction_type IS '指令类型：basket_trade/portfolio_rebalance/stop_loss';
COMMENT ON COLUMN trade_instructions.status IS '指令状态';
COMMENT ON COLUMN trade_instructions.parameters IS '指令参数（JSON格式）';
COMMENT ON COLUMN trade_instructions.execution_result IS '执行结果（JSON格式）';
COMMENT ON COLUMN trade_instructions.error_message IS '错误信息';

CREATE INDEX idx_trade_instructions_user_id ON trade_instructions(user_id);
CREATE INDEX idx_trade_instructions_status ON trade_instructions(status);
CREATE INDEX idx_trade_instructions_created_at ON trade_instructions(created_at DESC);

-- 订单模板表
CREATE TABLE order_templates (
    id VARCHAR(36) PRIMARY KEY,
    template_name VARCHAR(100) NOT NULL,
    user_id VARCHAR(36) NOT NULL REFERENCES sys_users(id),
    template_type VARCHAR(50) NOT NULL,
    parameters JSONB NOT NULL,
    is_default BOOLEAN DEFAULT FALSE,
    description TEXT,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

COMMENT ON TABLE order_templates IS '订单模板表';
COMMENT ON COLUMN order_templates.template_name IS '模板名称';
COMMENT ON COLUMN order_templates.user_id IS '用户ID';
COMMENT ON COLUMN order_templates.template_type IS '模板类型：limit/market/stop/basket';
COMMENT ON COLUMN order_templates.parameters IS '模板参数（JSON格式）';
COMMENT ON COLUMN order_templates.is_default IS '是否为默认模板';
COMMENT ON COLUMN order_templates.description IS '模板描述';

CREATE INDEX idx_order_templates_user_id ON order_templates(user_id);
CREATE INDEX idx_order_templates_type ON order_templates(template_type);

-- 交易费用明细表
CREATE TABLE trade_fees (
    id VARCHAR(36) PRIMARY KEY,
    trade_id VARCHAR(36) NOT NULL REFERENCES trades(trade_id) ON DELETE CASCADE,
    fee_type VARCHAR(50) NOT NULL,
    fee_amount NUMERIC(10, 4) NOT NULL,
    fee_rate NUMERIC(8,6),
    description TEXT,
    calculated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

COMMENT ON TABLE trade_fees IS '交易费用明细表';
COMMENT ON COLUMN trade_fees.trade_id IS '成交ID';
COMMENT ON COLUMN trade_fees.fee_type IS '费用类型：commission/tax/transfer/stamp';
COMMENT ON COLUMN trade_fees.fee_amount IS '费用金额';
COMMENT ON COLUMN trade_fees.fee_rate IS '费率';
COMMENT ON COLUMN trade_fees.description IS '描述';

CREATE INDEX idx_trade_fees_trade_id ON trade_fees(trade_id);
CREATE INDEX idx_trade_fees_type ON trade_fees(fee_type);

-- 持仓调整记录表
CREATE TABLE position_adjustments (
    id VARCHAR(36) PRIMARY KEY,
    position_id VARCHAR(36) NOT NULL REFERENCES positions(id) ON DELETE CASCADE,
    adjustment_type VARCHAR(50) NOT NULL,
    adjustment_date TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    volume_change INT NOT NULL,
    cost_price_change NUMERIC(10, 4),
    description TEXT,
    reference_id VARCHAR(100),
    reference_type VARCHAR(50),
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

COMMENT ON TABLE position_adjustments IS '持仓调整记录表';
COMMENT ON COLUMN position_adjustments.position_id IS '持仓ID';
COMMENT ON COLUMN position_adjustments.adjustment_type IS '调整类型：buy/sell/dividend/split/merge';
COMMENT ON COLUMN position_adjustments.adjustment_date IS '调整日期';
COMMENT ON COLUMN position_adjustments.volume_change IS '数量变化（正数为增，负数为减）';
COMMENT ON COLUMN position_adjustments.cost_price_change IS '成本价变化';
COMMENT ON COLUMN position_adjustments.description IS '描述';
COMMENT ON COLUMN position_adjustments.reference_id IS '关联ID';
COMMENT ON COLUMN position_adjustments.reference_type IS '关联类型';

CREATE INDEX idx_position_adjustments_position_id ON position_adjustments(position_id);
CREATE INDEX idx_position_adjustments_date ON position_adjustments(adjustment_date DESC);

-- 持仓快照表
CREATE TABLE position_snapshots (
    id VARCHAR(36) PRIMARY KEY,
    user_id VARCHAR(36) NOT NULL REFERENCES sys_users(id),
    account_id VARCHAR(36) NOT NULL REFERENCES accounts(id),
    ts_code VARCHAR(12) NOT NULL,
    snapshot_date DATE NOT NULL,
    volume INT NOT NULL DEFAULT 0,
    cost_price NUMERIC(10, 4) NOT NULL,
    market_value NUMERIC(16, 4) NOT NULL DEFAULT 0,
    last_price NUMERIC(10, 4),
    pnl NUMERIC(16, 4) DEFAULT 0,
    pnl_rate NUMERIC(10, 6) DEFAULT 0,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (account_id, ts_code, snapshot_date)
);

COMMENT ON TABLE position_snapshots IS '持仓快照表';
COMMENT ON COLUMN position_snapshots.user_id IS '用户ID';
COMMENT ON COLUMN position_snapshots.account_id IS '账户ID';
COMMENT ON COLUMN position_snapshots.ts_code IS '股票代码';
COMMENT ON COLUMN position_snapshots.snapshot_date IS '快照日期';
COMMENT ON COLUMN position_snapshots.volume IS '持仓数量';
COMMENT ON COLUMN position_snapshots.cost_price IS '成本价';
COMMENT ON COLUMN position_snapshots.market_value IS '持仓市值';
COMMENT ON COLUMN position_snapshots.last_price IS '最新价格';
COMMENT ON COLUMN position_snapshots.pnl IS '持仓盈亏';
COMMENT ON COLUMN position_snapshots.pnl_rate IS '盈亏率';

CREATE INDEX idx_position_snapshots_account_date ON position_snapshots(account_id, snapshot_date DESC);
CREATE INDEX idx_position_snapshots_ts_code ON position_snapshots(ts_code, snapshot_date);
CREATE INDEX idx_position_snapshots_user_date ON position_snapshots(user_id, snapshot_date DESC);

-- ------------------------------------------------------------
-- 1.6 篮子管理模块
-- ------------------------------------------------------------

-- 交易篮子表
CREATE TABLE baskets (
    id VARCHAR(50) PRIMARY KEY,
    name VARCHAR(100) NOT NULL,
    description TEXT,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

COMMENT ON TABLE baskets IS '交易篮子表';
COMMENT ON COLUMN baskets.id IS '篮子唯一标识符';
COMMENT ON COLUMN baskets.name IS '篮子名称';
COMMENT ON COLUMN baskets.description IS '篮子描述信息';
COMMENT ON COLUMN baskets.created_at IS '记录创建时间';
COMMENT ON COLUMN baskets.updated_at IS '记录最后更新时间';

-- 篮子成分表
CREATE TABLE basket_items (
    id VARCHAR(36) PRIMARY KEY,
    basket_id VARCHAR(50) NOT NULL REFERENCES baskets(id) ON DELETE CASCADE,
    ts_code VARCHAR(12) NOT NULL REFERENCES stock_basic(ts_code) ON DELETE CASCADE,
    weight FLOAT DEFAULT 0.0,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

COMMENT ON TABLE basket_items IS '篮子成分表';
COMMENT ON COLUMN basket_items.id IS '成分项唯一标识符';
COMMENT ON COLUMN basket_items.basket_id IS '关联篮子ID';
COMMENT ON COLUMN basket_items.ts_code IS '股票代码';
COMMENT ON COLUMN basket_items.weight IS '成分在篮子中的权重';
COMMENT ON COLUMN basket_items.created_at IS '记录创建时间';

CREATE INDEX idx_basket_items_basket_id ON basket_items(basket_id);
CREATE INDEX idx_basket_items_ts_code ON basket_items(ts_code);

-- ------------------------------------------------------------
-- 1.7 ETF基础数据
-- ------------------------------------------------------------

-- ETF基准指数列表信息（字段对齐 Tushare etf_index 接口）
CREATE TABLE IF NOT EXISTS etf_index (
    ts_code VARCHAR(20) PRIMARY KEY,
    indx_name VARCHAR(200),
    indx_csname VARCHAR(100),
    pub_party_name VARCHAR(200),
    pub_date TIMESTAMPTZ,
    base_date TIMESTAMPTZ,
    bp DOUBLE PRECISION,
    adj_circle VARCHAR(50),
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

COMMENT ON TABLE etf_index IS 'ETF基准指数列表信息（对齐 Tushare etf_index 接口）';
COMMENT ON COLUMN etf_index.ts_code IS '指数代码';
COMMENT ON COLUMN etf_index.indx_name IS '指数全称';
COMMENT ON COLUMN etf_index.indx_csname IS '指数简称';
COMMENT ON COLUMN etf_index.pub_party_name IS '发布机构';
COMMENT ON COLUMN etf_index.pub_date IS '发布日期';
COMMENT ON COLUMN etf_index.base_date IS '指数基日';
COMMENT ON COLUMN etf_index.bp IS '指数基点';
COMMENT ON COLUMN etf_index.adj_circle IS '调整周期';

-- ETF基础信息表
CREATE TABLE IF NOT EXISTS etf_basic (
    ts_code VARCHAR(20) PRIMARY KEY,
    name VARCHAR(100),
    management VARCHAR(200),
    custodian VARCHAR(200),
    fund_type VARCHAR(50),
    found_date TIMESTAMPTZ,
    due_date TIMESTAMPTZ,
    list_date TIMESTAMPTZ,
    issue_date TIMESTAMPTZ,
    delist_date TIMESTAMPTZ,
    issue_amount DOUBLE PRECISION,
    m_fee DOUBLE PRECISION,
    c_fee DOUBLE PRECISION,
    duration_year DOUBLE PRECISION,
    p_value DOUBLE PRECISION,
    min_amount DOUBLE PRECISION,
    exp_return DOUBLE PRECISION,
    benchmark VARCHAR(200),
    list_status VARCHAR(1),
    invest_type VARCHAR(100),
    market VARCHAR(2),
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

COMMENT ON TABLE etf_basic IS '国内ETF基础信息（字段对齐 Tushare fund_basic）';
COMMENT ON COLUMN etf_basic.ts_code IS '基金代码';
COMMENT ON COLUMN etf_basic.name IS '基金简称';
COMMENT ON COLUMN etf_basic.management IS '管理人';
COMMENT ON COLUMN etf_basic.custodian IS '托管人';
COMMENT ON COLUMN etf_basic.fund_type IS '投资类型';
COMMENT ON COLUMN etf_basic.found_date IS '成立日期';
COMMENT ON COLUMN etf_basic.list_date IS '上市日期';
COMMENT ON COLUMN etf_basic.list_status IS '上市状态: L=上市 D=退市 P=待上市';
COMMENT ON COLUMN etf_basic.market IS '市场: E-上交所 S-深交所';
COMMENT ON COLUMN etf_basic.benchmark IS '业绩基准';

-- ------------------------------------------------------------
-- 1.8 回测模块
-- ------------------------------------------------------------

-- 回测任务表
CREATE TABLE backtest_tasks (
    id VARCHAR(36) PRIMARY KEY,
    user_id VARCHAR(36) NOT NULL REFERENCES sys_users(id),
    strategy_id VARCHAR(36) REFERENCES strategies(id),           -- v3.3: 改为可选
    scenario_id VARCHAR(36),                                     -- v3.3: 独立回测场景
    name VARCHAR(100) NOT NULL,
    description TEXT,
    status VARCHAR(20) NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'running', 'completed', 'failed', 'cancelled')),
    config JSONB NOT NULL DEFAULT '{}'::JSONB,
    progress FLOAT DEFAULT 0,
    result JSONB,
    error_message TEXT,
    started_at TIMESTAMPTZ,
    completed_at TIMESTAMPTZ,
    strategy_version_id VARCHAR(36),                             -- v3.3: 回测使用的策略版本ID
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

COMMENT ON TABLE backtest_tasks IS '回测任务表';
COMMENT ON COLUMN backtest_tasks.id IS '任务唯一标识';
COMMENT ON COLUMN backtest_tasks.user_id IS '发起回测的用户ID';
COMMENT ON COLUMN backtest_tasks.strategy_id IS 'v3.3: 关联策略（可选，独立回测可为 NULL)';
COMMENT ON COLUMN backtest_tasks.scenario_id IS 'v3.3: 关联回测场景（独立回测模式）';
COMMENT ON COLUMN backtest_tasks.name IS '回测任务名称';
COMMENT ON COLUMN backtest_tasks.description IS '回测任务描述';
COMMENT ON COLUMN backtest_tasks.status IS '任务状态：pending-等待中, running-运行中, completed-完成, failed-失败, cancelled-已取消';
COMMENT ON COLUMN backtest_tasks.config IS '回测配置（JSON格式）';
COMMENT ON COLUMN backtest_tasks.progress IS '回测进度（百分比）';
COMMENT ON COLUMN backtest_tasks.result IS '回测结果（JSON格式，包含汇总指标）';
COMMENT ON COLUMN backtest_tasks.error_message IS '错误信息（如果任务失败）';
COMMENT ON COLUMN backtest_tasks.started_at IS '任务开始时间';
COMMENT ON COLUMN backtest_tasks.completed_at IS '任务完成时间';
COMMENT ON COLUMN backtest_tasks.strategy_version_id IS 'v3.1: 关联的策略版本ID，用于溯源回测使用的策略版本';

-- 回测交易记录表
CREATE TABLE backtest_trades (
    id VARCHAR(36) PRIMARY KEY,
    task_id VARCHAR(36) NOT NULL REFERENCES backtest_tasks(id) ON DELETE CASCADE,  -- v3.3 ON DELETE CASCADE
    trade_time TIMESTAMPTZ NOT NULL,
    ts_code VARCHAR(12) NOT NULL,
    direction VARCHAR(10) NOT NULL CHECK (direction IN ('buy', 'sell', 'short', 'cover')),  -- v2.4: 扩展支持做空/平仓
    price NUMERIC(10, 4) NOT NULL,
    volume INT NOT NULL,
    value NUMERIC(16, 4) NOT NULL,
    commission NUMERIC(10, 4) NOT NULL,
    tax NUMERIC(10, 4) NOT NULL,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

COMMENT ON TABLE backtest_trades IS '回测交易记录表';
COMMENT ON COLUMN backtest_trades.task_id IS '关联的回测任务ID';
COMMENT ON COLUMN backtest_trades.trade_time IS '交易时间';
COMMENT ON COLUMN backtest_trades.ts_code IS '股票代码';
COMMENT ON COLUMN backtest_trades.direction IS '交易方向：buy-买入, sell-卖出';
COMMENT ON COLUMN backtest_trades.price IS '成交价格';
COMMENT ON COLUMN backtest_trades.volume IS '成交数量（股）';
COMMENT ON COLUMN backtest_trades.value IS '成交金额';
COMMENT ON COLUMN backtest_trades.commission IS '交易佣金';
COMMENT ON COLUMN backtest_trades.tax IS '交易税费';

-- 回测持仓快照表
CREATE TABLE backtest_positions (
    id VARCHAR(36) PRIMARY KEY,
    task_id VARCHAR(36) NOT NULL REFERENCES backtest_tasks(id) ON DELETE CASCADE,  -- v3.3 ON DELETE CASCADE
    trade_date DATE NOT NULL,
    ts_code VARCHAR(12) NOT NULL,
    volume INT NOT NULL DEFAULT 0,
    cost_price NUMERIC(10, 4) NOT NULL,
    market_value NUMERIC(16, 4) NOT NULL,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (task_id, trade_date, ts_code)
);

COMMENT ON TABLE backtest_positions IS '回测持仓快照表';
COMMENT ON COLUMN backtest_positions.task_id IS '关联的回测任务ID';
COMMENT ON COLUMN backtest_positions.trade_date IS '交易日';
COMMENT ON COLUMN backtest_positions.ts_code IS '股票代码';
COMMENT ON COLUMN backtest_positions.volume IS '持仓数量';
COMMENT ON COLUMN backtest_positions.cost_price IS '平均成本价';
COMMENT ON COLUMN backtest_positions.market_value IS '持仓市值';

-- 回测参数配置表
CREATE TABLE backtest_parameters (
    id VARCHAR(36) PRIMARY KEY,
    task_id VARCHAR(36) NOT NULL REFERENCES backtest_tasks(id) ON DELETE CASCADE,  -- v3.3 ON DELETE CASCADE
    param_category VARCHAR(50) NOT NULL,
    param_name VARCHAR(100) NOT NULL,
    param_value JSONB NOT NULL,
    description TEXT,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

COMMENT ON TABLE backtest_parameters IS '回测参数配置表';
COMMENT ON COLUMN backtest_parameters.task_id IS '回测任务ID';
COMMENT ON COLUMN backtest_parameters.param_category IS '参数分类：market/cost/risk/strategy';
COMMENT ON COLUMN backtest_parameters.param_name IS '参数名称';
COMMENT ON COLUMN backtest_parameters.param_value IS '参数值（JSON格式）';
COMMENT ON COLUMN backtest_parameters.description IS '参数描述';

CREATE INDEX IF NOT EXISTS idx_backtest_parameters_task_id ON backtest_parameters(task_id);

-- 回测场景表
CREATE TABLE backtest_scenarios (
    id VARCHAR(36) PRIMARY KEY,
    code TEXT,                                              -- v3.3: 策略代码（独立于strategies）
    parameters JSONB DEFAULT '{}'::JSONB,                   -- v3.3: 参数快照
    template_id VARCHAR(36),                                -- v3.3: 来源模板
    source_strategy_id VARCHAR(36),                          -- v3.3: 来源策略
    -- ⚠️ 2026-09-19 补：现有库（dev）对本列有 CHECK，本脚本缺 → 补齐（与 dev 一致）
    status VARCHAR(20) DEFAULT 'draft' CHECK (status IN ('draft', 'completed', 'promoted', 'archived', 'discarded')),  -- v3.3: 场景状态
    archived_at TIMESTAMPTZ,                                -- v3.3: 归档时间
    discarded_at TIMESTAMPTZ,                               -- v3.3: 丢弃时间
    scenario_id VARCHAR(36) NOT NULL UNIQUE,
    scenario_name VARCHAR(100) NOT NULL,
    description TEXT,
    market_conditions JSONB NOT NULL,
    economic_conditions JSONB,
    risk_factors JSONB,
    created_by VARCHAR(36) REFERENCES sys_users(id),
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

COMMENT ON TABLE backtest_scenarios IS '回测场景表';
COMMENT ON COLUMN backtest_scenarios.scenario_id IS '场景ID（UUID）';
COMMENT ON COLUMN backtest_scenarios.scenario_name IS '场景名称';
COMMENT ON COLUMN backtest_scenarios.description IS '场景描述';
COMMENT ON COLUMN backtest_scenarios.market_conditions IS '市场条件（JSON格式）';
COMMENT ON COLUMN backtest_scenarios.economic_conditions IS '经济条件（JSON格式）';
COMMENT ON COLUMN backtest_scenarios.risk_factors IS '风险因子（JSON格式）';
COMMENT ON COLUMN backtest_scenarios.created_by IS '创建人ID';

CREATE INDEX idx_backtest_scenarios_name ON backtest_scenarios(scenario_name);

-- 回测对比结果表
CREATE TABLE backtest_comparisons (
    id VARCHAR(36) PRIMARY KEY,
    comparison_id VARCHAR(36) NOT NULL UNIQUE,
    comparison_name VARCHAR(100) NOT NULL,
    description TEXT,
    base_task_id VARCHAR(36) REFERENCES backtest_tasks(id),
    compared_tasks JSONB NOT NULL,
    comparison_metrics JSONB NOT NULL,
    comparison_results JSONB,
    created_by VARCHAR(36) REFERENCES sys_users(id),
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

COMMENT ON TABLE backtest_comparisons IS '回测对比结果表';
COMMENT ON COLUMN backtest_comparisons.comparison_id IS '对比ID（UUID）';
COMMENT ON COLUMN backtest_comparisons.comparison_name IS '对比名称';
COMMENT ON COLUMN backtest_comparisons.description IS '对比描述';
COMMENT ON COLUMN backtest_comparisons.base_task_id IS '基准回测任务ID';
COMMENT ON COLUMN backtest_comparisons.compared_tasks IS '对比任务列表（JSON格式）';
COMMENT ON COLUMN backtest_comparisons.comparison_metrics IS '对比指标（JSON格式）';
COMMENT ON COLUMN backtest_comparisons.comparison_results IS '对比结果（JSON格式）';
COMMENT ON COLUMN backtest_comparisons.created_by IS '创建人ID';

CREATE INDEX idx_backtest_comparisons_name ON backtest_comparisons(comparison_name);

-- 回测资源使用表
CREATE TABLE backtest_resource_usage (
    id VARCHAR(36) PRIMARY KEY,
    task_id VARCHAR(36) NOT NULL REFERENCES backtest_tasks(id) ON DELETE CASCADE,  -- v3.3 ON DELETE CASCADE
    resource_type VARCHAR(50) NOT NULL,
    metric_name VARCHAR(100) NOT NULL,
    metric_value NUMERIC(18,6) NOT NULL,
    unit VARCHAR(20),
    recorded_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

COMMENT ON TABLE backtest_resource_usage IS '回测资源使用表';
COMMENT ON COLUMN backtest_resource_usage.task_id IS '回测任务ID';
COMMENT ON COLUMN backtest_resource_usage.resource_type IS '资源类型：cpu/memory/disk/network';
COMMENT ON COLUMN backtest_resource_usage.metric_name IS '指标名称';
COMMENT ON COLUMN backtest_resource_usage.metric_value IS '指标值';
COMMENT ON COLUMN backtest_resource_usage.unit IS '单位';
COMMENT ON COLUMN backtest_resource_usage.recorded_at IS '记录时间';

CREATE INDEX idx_backtest_resource_usage_task_id ON backtest_resource_usage(task_id);
CREATE INDEX idx_backtest_resource_usage_type ON backtest_resource_usage(resource_type);

-- ------------------------------------------------------------
-- 1.9 风控管理模块
-- ------------------------------------------------------------

-- 风控规则表
CREATE TABLE risk_rules (
    id VARCHAR(36) PRIMARY KEY,
    rule_name VARCHAR(100) NOT NULL,
    rule_type VARCHAR(50) NOT NULL,
    condition JSONB NOT NULL,
    action VARCHAR(50) NOT NULL,
    is_active BOOLEAN DEFAULT TRUE,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

COMMENT ON TABLE risk_rules IS '风控规则配置表';
COMMENT ON COLUMN risk_rules.rule_name IS '风控规则名称';
COMMENT ON COLUMN risk_rules.rule_type IS '规则类型：position_limit-持仓限制, daily_loss_limit-单日亏损限制, blacklist-黑名单, etc.';
COMMENT ON COLUMN risk_rules.condition IS '规则触发条件（JSON格式，如{"max_position_ratio": 0.2, "max_daily_loss": 0.05}）';
COMMENT ON COLUMN risk_rules.action IS '触发动作：alert-报警, stop_strategy-停止策略, cancel_orders-撤单, etc.';
COMMENT ON COLUMN risk_rules.is_active IS '规则是否启用';

-- ------------------------------------------------------------
-- 1.10 系统管理表
-- ------------------------------------------------------------

-- 数据同步任务记录表
CREATE TABLE data_sync_tasks (
    id VARCHAR(36) PRIMARY KEY,
    task_id VARCHAR(64) NOT NULL UNIQUE,
    parent_task_id VARCHAR(64),  -- 2026-09-19 对齐 dev：原 VARCHAR(36) 偏窄
    -- 修复 2026-08：batch/child 两层任务体系关联列（ORM business_models.py 已有，此处补建）
    task_type VARCHAR(50) NOT NULL,
    user_id VARCHAR(36) REFERENCES sys_users(id),
    data_types JSON,
    status VARCHAR(20) NOT NULL CHECK (status IN ('pending', 'running', 'completed', 'failed', 'cancelled')),
    start_time TIMESTAMPTZ,
    end_time TIMESTAMPTZ,
    parameters JSON,
    total_records INT DEFAULT 0,
    processed_records INT DEFAULT 0,
    records_processed INT DEFAULT 0,
    records_succeeded INT DEFAULT 0,
    records_failed INT DEFAULT 0,
    error_message TEXT,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    completed_at TIMESTAMPTZ
);

-- 索引：parent_only 任务列表查询（parent_task_id IS NULL / = 查询）
CREATE INDEX IF NOT EXISTS idx_data_sync_tasks_parent ON data_sync_tasks(parent_task_id);

-- 迁移语句（已建库环境执行）：
-- ALTER TABLE data_sync_tasks ADD COLUMN IF NOT EXISTS parent_task_id VARCHAR(36);
-- CREATE INDEX IF NOT EXISTS idx_data_sync_tasks_parent ON data_sync_tasks(parent_task_id);

COMMENT ON TABLE data_sync_tasks IS '数据同步任务记录表';
COMMENT ON COLUMN data_sync_tasks.task_id IS '任务唯一标识符（如 sync_abc12345）';
COMMENT ON COLUMN data_sync_tasks.task_type IS '任务类型：daily-日线, minute-分钟线, financial-财务数据, etc.';
COMMENT ON COLUMN data_sync_tasks.user_id IS '用户ID';
COMMENT ON COLUMN data_sync_tasks.data_types IS '数据类型列表（JSON格式）';
COMMENT ON COLUMN data_sync_tasks.status IS '任务状态：pending-等待中, running-执行中, completed-成功, failed-失败, cancelled-已取消';
COMMENT ON COLUMN data_sync_tasks.start_time IS '任务开始时间';
COMMENT ON COLUMN data_sync_tasks.end_time IS '任务结束时间';
COMMENT ON COLUMN data_sync_tasks.parameters IS '任务参数（JSON格式）';
COMMENT ON COLUMN data_sync_tasks.total_records IS '总记录数';
COMMENT ON COLUMN data_sync_tasks.processed_records IS '已处理记录数';
COMMENT ON COLUMN data_sync_tasks.records_processed IS '已处理记录数（别名）';
COMMENT ON COLUMN data_sync_tasks.records_succeeded IS '成功记录数';
COMMENT ON COLUMN data_sync_tasks.records_failed IS '失败记录数';
COMMENT ON COLUMN data_sync_tasks.error_message IS '错误信息（如果任务失败）';
COMMENT ON COLUMN data_sync_tasks.completed_at IS '完成时间';

-- 系统配置表
CREATE TABLE system_configs (
    id VARCHAR(36) PRIMARY KEY,
    config_key VARCHAR(100) NOT NULL UNIQUE,
    config_value TEXT NOT NULL,
    config_type VARCHAR(50) DEFAULT 'string',
    description TEXT,
    is_public BOOLEAN DEFAULT FALSE,
    created_by VARCHAR(36) REFERENCES sys_users(id),
    updated_by VARCHAR(36) REFERENCES sys_users(id),
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

COMMENT ON TABLE system_configs IS '系统配置表';
COMMENT ON COLUMN system_configs.config_key IS '配置键（唯一）';
COMMENT ON COLUMN system_configs.config_value IS '配置值';
COMMENT ON COLUMN system_configs.config_type IS '配置类型：string, int, float, bool, json';
COMMENT ON COLUMN system_configs.description IS '配置描述';
COMMENT ON COLUMN system_configs.is_public IS '是否公开配置';
COMMENT ON COLUMN system_configs.created_by IS '创建人';
COMMENT ON COLUMN system_configs.updated_by IS '更新人';

-- 定时任务调度表
CREATE TABLE scheduled_tasks (
    id VARCHAR(36) PRIMARY KEY,
    task_name VARCHAR(100) NOT NULL,
    task_type VARCHAR(50) NOT NULL,
    task_config JSONB NOT NULL,
    cron_expression VARCHAR(100),
    status VARCHAR(20) DEFAULT 'active',
    last_run_time TIMESTAMPTZ,
    next_run_time TIMESTAMPTZ,
    run_count INT DEFAULT 0,
    error_count INT DEFAULT 0,
    last_error TEXT,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

COMMENT ON TABLE scheduled_tasks IS '定时任务调度表';
COMMENT ON COLUMN scheduled_tasks.task_name IS '任务名称';
COMMENT ON COLUMN scheduled_tasks.task_type IS '任务类型：data_sync, strategy_run, report_gen, etc.';
COMMENT ON COLUMN scheduled_tasks.task_config IS '任务配置（JSON格式）';
COMMENT ON COLUMN scheduled_tasks.cron_expression IS 'Cron表达式';
COMMENT ON COLUMN scheduled_tasks.status IS '任务状态：active, paused, disabled';
COMMENT ON COLUMN scheduled_tasks.last_run_time IS '最后执行时间';
COMMENT ON COLUMN scheduled_tasks.next_run_time IS '下次执行时间';
COMMENT ON COLUMN scheduled_tasks.run_count IS '执行次数';
COMMENT ON COLUMN scheduled_tasks.error_count IS '错误次数';
COMMENT ON COLUMN scheduled_tasks.last_error IS '最后错误信息';

-- 系统操作日志表
CREATE TABLE system_logs (
    id VARCHAR(36) PRIMARY KEY,
    log_level VARCHAR(20) NOT NULL,
    module VARCHAR(50) NOT NULL,
    user_id VARCHAR(36) REFERENCES sys_users(id),
    action VARCHAR(100) NOT NULL,
    details TEXT,
    ip_address VARCHAR(50),
    user_agent TEXT,
    execution_time INTEGER,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

COMMENT ON TABLE system_logs IS '系统操作日志表';
COMMENT ON COLUMN system_logs.log_level IS '日志级别：DEBUG, INFO, WARNING, ERROR, CRITICAL';
COMMENT ON COLUMN system_logs.module IS '模块名称';
COMMENT ON COLUMN system_logs.user_id IS '操作用户ID';
COMMENT ON COLUMN system_logs.action IS '操作行为';
COMMENT ON COLUMN system_logs.details IS '操作详情（JSON格式）';
COMMENT ON COLUMN system_logs.ip_address IS 'IP地址';
COMMENT ON COLUMN system_logs.user_agent IS '用户代理';
COMMENT ON COLUMN system_logs.execution_time IS '执行时间（毫秒）';

CREATE INDEX idx_system_logs_created_at ON system_logs(created_at);
CREATE INDEX idx_system_logs_user_id ON system_logs(user_id);
CREATE INDEX idx_system_logs_module ON system_logs(module);
CREATE INDEX idx_system_logs_log_level ON system_logs(log_level);

-- 操作日志表
CREATE TABLE sys_operation_logs (
    id VARCHAR(36) PRIMARY KEY,
    user_id VARCHAR(36) NOT NULL REFERENCES sys_users(id),
    module VARCHAR(50) NOT NULL,
    operation VARCHAR(50) NOT NULL,
    action VARCHAR(100) NOT NULL,
    details JSONB,
    ip_address VARCHAR(50),
    user_agent TEXT,
    status VARCHAR(20) DEFAULT 'success' CHECK (status IN ('success', 'failed', 'pending')),
    error_message TEXT,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

COMMENT ON TABLE sys_operation_logs IS '系统操作日志表';
COMMENT ON COLUMN sys_operation_logs.user_id IS '操作用户ID';
COMMENT ON COLUMN sys_operation_logs.module IS '操作所属模块';
COMMENT ON COLUMN sys_operation_logs.operation IS '操作类型（create, update, delete, query, execute等）';
COMMENT ON COLUMN sys_operation_logs.action IS '具体操作描述';
COMMENT ON COLUMN sys_operation_logs.details IS '操作详情（JSON格式）';
COMMENT ON COLUMN sys_operation_logs.ip_address IS '操作者IP地址';
COMMENT ON COLUMN sys_operation_logs.user_agent IS '用户代理信息';
COMMENT ON COLUMN sys_operation_logs.status IS '操作状态';

CREATE INDEX idx_sys_operation_logs_user_id ON sys_operation_logs(user_id);
CREATE INDEX idx_sys_operation_logs_module ON sys_operation_logs(module);
CREATE INDEX idx_sys_operation_logs_created_at ON sys_operation_logs(created_at DESC);

-- 通用审计日志表（AuditLog 模型 / AuditRepository 写入，Shared 层 AuditLogger 使用）
CREATE TABLE audit_logs (
    id VARCHAR(36) PRIMARY KEY,
    user_id VARCHAR(36) REFERENCES sys_users(id),
    username VARCHAR(100),
    action_type VARCHAR(50) NOT NULL,
    resource_type VARCHAR(100) NOT NULL,
    resource_id VARCHAR(100),
    resource_name VARCHAR(255),
    old_values JSONB,
    new_values JSONB,
    changed_fields JSONB,
    ip_address VARCHAR(50),
    user_agent TEXT,
    status VARCHAR(20) DEFAULT 'success',
    error_message TEXT,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

COMMENT ON TABLE audit_logs IS '通用审计日志表';
COMMENT ON COLUMN audit_logs.action_type IS '操作类型：login/logout/create/read/update/delete/execute/access/authorize/config_change/security_event/system_event';
COMMENT ON COLUMN audit_logs.resource_type IS '资源类型';
COMMENT ON COLUMN audit_logs.new_values IS '新值（JSON格式）';
COMMENT ON COLUMN audit_logs.status IS '操作状态：success/failure/partial';

CREATE INDEX idx_audit_logs_action_type ON audit_logs(action_type);
CREATE INDEX idx_audit_logs_resource_type ON audit_logs(resource_type);
CREATE INDEX idx_audit_logs_created_at_user ON audit_logs(created_at, user_id);
CREATE INDEX idx_audit_logs_user_id ON audit_logs(user_id);

-- 审计日志表
CREATE TABLE sys_audit_logs (
    id VARCHAR(36) PRIMARY KEY,
    audit_type VARCHAR(50) NOT NULL CHECK (audit_type IN ('login', 'logout', 'access', 'data_change', 'config_change', 'security_event')),
    user_id VARCHAR(36) REFERENCES sys_users(id),
    username VARCHAR(50),
    ip_address VARCHAR(50),
    resource_type VARCHAR(50),
    resource_id VARCHAR(100),
    action VARCHAR(100) NOT NULL,
    before_state JSONB,
    after_state JSONB,
    changes JSONB,
    is_success BOOLEAN DEFAULT TRUE,
    error_message TEXT,
    session_id VARCHAR(100),
    user_agent TEXT,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

COMMENT ON TABLE sys_audit_logs IS '系统审计日志表';
COMMENT ON COLUMN sys_audit_logs.audit_type IS '审计类型';
COMMENT ON COLUMN sys_audit_logs.resource_type IS '资源类型（user, strategy, order, config等）';
COMMENT ON COLUMN sys_audit_logs.resource_id IS '资源ID';
COMMENT ON COLUMN sys_audit_logs.before_state IS '变更前状态（JSON格式）';
COMMENT ON COLUMN sys_audit_logs.after_state IS '变更后状态（JSON格式）';
COMMENT ON COLUMN sys_audit_logs.changes IS '变更内容（JSON格式，只记录变化的字段）';

CREATE INDEX idx_sys_audit_logs_user_id ON sys_audit_logs(user_id);
CREATE INDEX idx_sys_audit_logs_audit_type ON sys_audit_logs(audit_type);
CREATE INDEX idx_sys_audit_logs_resource ON sys_audit_logs(resource_type, resource_id);
CREATE INDEX idx_sys_audit_logs_created_at ON sys_audit_logs(created_at DESC);

-- 消息通知表
CREATE TABLE sys_notifications (
    id VARCHAR(36) PRIMARY KEY,
    notification_type VARCHAR(50) NOT NULL CHECK (notification_type IN ('system', 'alert', 'trade', 'strategy', 'data', 'report')),
    priority VARCHAR(20) DEFAULT 'normal' CHECK (priority IN ('low', 'normal', 'high', 'urgent')),
    title VARCHAR(200) NOT NULL,
    content TEXT NOT NULL,
    metainfo JSONB,
    sender_type VARCHAR(50) DEFAULT 'system',
    sender_id VARCHAR(100),
    recipient_type VARCHAR(20) DEFAULT 'user' CHECK (recipient_type IN ('user', 'role', 'all')),
    recipient_id VARCHAR(36),
    is_read BOOLEAN DEFAULT FALSE,
    read_at TIMESTAMPTZ,
    expires_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

COMMENT ON TABLE sys_notifications IS '系统消息通知表';
COMMENT ON COLUMN sys_notifications.notification_type IS '通知类型';
COMMENT ON COLUMN sys_notifications.priority IS '优先级';
COMMENT ON COLUMN sys_notifications.sender_type IS '发送者类型（system, user, strategy, monitor等）';
COMMENT ON COLUMN sys_notifications.sender_id IS '发送者ID';
COMMENT ON COLUMN sys_notifications.recipient_type IS '接收者类型';
COMMENT ON COLUMN sys_notifications.recipient_id IS '接收者ID（用户ID或角色ID）';
COMMENT ON COLUMN sys_notifications.expires_at IS '过期时间';

CREATE INDEX idx_sys_notifications_recipient ON sys_notifications(recipient_type, recipient_id);
CREATE INDEX idx_sys_notifications_read_status ON sys_notifications(is_read);
CREATE INDEX idx_sys_notifications_created_at ON sys_notifications(created_at DESC);
CREATE INDEX idx_sys_notifications_type ON sys_notifications(notification_type);

-- 任务调度表
CREATE TABLE sys_scheduled_tasks (
    id VARCHAR(50) PRIMARY KEY,
    task_name VARCHAR(100) NOT NULL,
    task_type VARCHAR(50) NOT NULL CHECK (task_type IN ('cron', 'interval', 'date', 'manual')),
    task_module VARCHAR(50) NOT NULL,
    schedule_config JSONB NOT NULL,
    task_config JSONB DEFAULT '{}'::JSONB,
    last_run_at TIMESTAMPTZ,
    last_run_result VARCHAR(20),
    last_run_duration INT,
    next_run_at TIMESTAMPTZ,
    total_runs INT DEFAULT 0,
    success_runs INT DEFAULT 0,
    failed_runs INT DEFAULT 0,
    is_active BOOLEAN DEFAULT TRUE,
    max_retries INT DEFAULT 3,
    retry_delay INT DEFAULT 60,
    timeout_seconds INT DEFAULT 300,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

COMMENT ON TABLE sys_scheduled_tasks IS '系统定时任务调度表';
COMMENT ON COLUMN sys_scheduled_tasks.id IS '任务唯一标识';
COMMENT ON COLUMN sys_scheduled_tasks.task_name IS '任务名称';
COMMENT ON COLUMN sys_scheduled_tasks.task_type IS '任务调度类型（cron表达式、时间间隔、指定时间、手动）';
COMMENT ON COLUMN sys_scheduled_tasks.task_module IS '任务所属模块';
COMMENT ON COLUMN sys_scheduled_tasks.schedule_config IS '调度配置（JSON格式，如cron表达式）';
COMMENT ON COLUMN sys_scheduled_tasks.task_config IS '任务配置（JSON格式）';
COMMENT ON COLUMN sys_scheduled_tasks.last_run_result IS '上次运行结果（success, failed, skipped）';

CREATE INDEX idx_sys_scheduled_tasks_active ON sys_scheduled_tasks(is_active);
CREATE INDEX idx_sys_scheduled_tasks_next_run ON sys_scheduled_tasks(next_run_at);
CREATE INDEX idx_sys_scheduled_tasks_module ON sys_scheduled_tasks(task_module);

-- 报警记录表
CREATE TABLE monitor_alerts (
    id VARCHAR(36) PRIMARY KEY,
    alert_type VARCHAR(50) NOT NULL,
    alert_level VARCHAR(20) NOT NULL CHECK (alert_level IN ('critical', 'warning', 'info')),
    source_module VARCHAR(50) NOT NULL,
    source_id VARCHAR(100),
    title VARCHAR(200) NOT NULL,
    message TEXT NOT NULL,
    metainfo JSONB,
    status VARCHAR(20) DEFAULT 'active' CHECK (status IN ('active', 'acknowledged', 'resolved', 'suppressed')),
    acknowledged_by VARCHAR(36) REFERENCES sys_users(id),
    acknowledged_at TIMESTAMPTZ,
    resolved_by VARCHAR(36) REFERENCES sys_users(id),
    resolved_at TIMESTAMPTZ,
    notification_sent BOOLEAN DEFAULT FALSE,
    notification_channels JSONB DEFAULT '["email", "wechat"]'::JSONB,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

COMMENT ON TABLE monitor_alerts IS '监控报警记录表';
COMMENT ON COLUMN monitor_alerts.alert_type IS '报警类型（system_error, risk_trigger, data_quality, performance等）';
COMMENT ON COLUMN monitor_alerts.alert_level IS '报警级别';
COMMENT ON COLUMN monitor_alerts.source_module IS '报警来源模块';
COMMENT ON COLUMN monitor_alerts.source_id IS '报警来源ID（如策略ID、任务ID等）';
COMMENT ON COLUMN monitor_alerts.title IS '报警标题';
COMMENT ON COLUMN monitor_alerts.message IS '报警详细信息';
COMMENT ON COLUMN monitor_alerts.metainfo IS '报警元数据（JSON格式）';
COMMENT ON COLUMN monitor_alerts.status IS '报警状态';
COMMENT ON COLUMN monitor_alerts.notification_channels IS '通知渠道（email, wechat, dingtalk, sms等）';

CREATE INDEX idx_monitor_alerts_status ON monitor_alerts(status);
CREATE INDEX idx_monitor_alerts_level ON monitor_alerts(alert_level);
CREATE INDEX idx_monitor_alerts_type ON monitor_alerts(alert_type);
CREATE INDEX idx_monitor_alerts_created_at ON monitor_alerts(created_at DESC);
CREATE INDEX idx_monitor_alerts_source ON monitor_alerts(source_module, source_id);

-- 监控任务表
CREATE TABLE monitor_tasks (
    id VARCHAR(36) PRIMARY KEY,
    task_name VARCHAR(100) NOT NULL,
    task_type VARCHAR(50) NOT NULL,
    target_type VARCHAR(50) NOT NULL,
    target_id VARCHAR(100),
    schedule_config JSONB NOT NULL,
    check_config JSONB NOT NULL,
    alert_config JSONB,
    is_active BOOLEAN DEFAULT TRUE,
    last_run_at TIMESTAMPTZ,
    next_run_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

COMMENT ON TABLE monitor_tasks IS '监控任务表';
COMMENT ON COLUMN monitor_tasks.task_name IS '任务名称';
COMMENT ON COLUMN monitor_tasks.task_type IS '任务类型：system/strategy/data/trade';
COMMENT ON COLUMN monitor_tasks.target_type IS '监控目标类型';
COMMENT ON COLUMN monitor_tasks.target_id IS '监控目标ID';
COMMENT ON COLUMN monitor_tasks.schedule_config IS '调度配置（JSON格式）';
COMMENT ON COLUMN monitor_tasks.check_config IS '检查配置（JSON格式）';
COMMENT ON COLUMN monitor_tasks.alert_config IS '报警配置（JSON格式）';
COMMENT ON COLUMN monitor_tasks.is_active IS '是否激活';

CREATE INDEX idx_monitor_tasks_type ON monitor_tasks(task_type);
CREATE INDEX idx_monitor_tasks_active ON monitor_tasks(is_active);

-- 监控阈值配置表
CREATE TABLE monitor_thresholds (
    id VARCHAR(36) PRIMARY KEY,
    metric_type VARCHAR(50) NOT NULL,
    metric_name VARCHAR(100) NOT NULL,
    warning_threshold NUMERIC(18,6),
    critical_threshold NUMERIC(18,6),
    min_value NUMERIC(18,6),
    max_value NUMERIC(18,6),
    unit VARCHAR(20),
    description TEXT,
    is_active BOOLEAN DEFAULT TRUE,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

COMMENT ON TABLE monitor_thresholds IS '监控阈值配置表';
COMMENT ON COLUMN monitor_thresholds.metric_type IS '指标类型';
COMMENT ON COLUMN monitor_thresholds.metric_name IS '指标名称';
COMMENT ON COLUMN monitor_thresholds.warning_threshold IS '警告阈值';
COMMENT ON COLUMN monitor_thresholds.critical_threshold IS '严重阈值';
COMMENT ON COLUMN monitor_thresholds.min_value IS '最小值';
COMMENT ON COLUMN monitor_thresholds.max_value IS '最大值';
COMMENT ON COLUMN monitor_thresholds.unit IS '单位';
COMMENT ON COLUMN monitor_thresholds.description IS '描述';

CREATE INDEX idx_monitor_thresholds_type ON monitor_thresholds(metric_type);

-- 报警模板表
CREATE TABLE alert_templates (
    id VARCHAR(36) PRIMARY KEY,
    template_name VARCHAR(100) NOT NULL,
    alert_type VARCHAR(50) NOT NULL,
    alert_level VARCHAR(20) NOT NULL,
    title_template TEXT NOT NULL,
    message_template TEXT NOT NULL,
    notification_channels JSONB DEFAULT '["email"]'::JSONB,
    is_active BOOLEAN DEFAULT TRUE,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

COMMENT ON TABLE alert_templates IS '报警模板表';
COMMENT ON COLUMN alert_templates.template_name IS '模板名称';
COMMENT ON COLUMN alert_templates.alert_type IS '报警类型';
COMMENT ON COLUMN alert_templates.alert_level IS '报警级别';
COMMENT ON COLUMN alert_templates.title_template IS '标题模板';
COMMENT ON COLUMN alert_templates.message_template IS '消息模板';
COMMENT ON COLUMN alert_templates.notification_channels IS '通知渠道';

CREATE INDEX idx_alert_templates_type ON alert_templates(alert_type);

-- 报警发送日志表
CREATE TABLE alert_delivery_logs (
    id VARCHAR(36) PRIMARY KEY,
    alert_id VARCHAR(36) NOT NULL REFERENCES monitor_alerts(id) ON DELETE CASCADE,
    channel VARCHAR(50) NOT NULL,
    recipient VARCHAR(200) NOT NULL,
    status VARCHAR(20) DEFAULT 'pending' CHECK (status IN ('pending', 'sent', 'failed', 'delivered')),
    sent_at TIMESTAMPTZ,
    delivered_at TIMESTAMPTZ,
    error_message TEXT,
    retry_count INT DEFAULT 0,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

COMMENT ON TABLE alert_delivery_logs IS '报警发送日志表';
COMMENT ON COLUMN alert_delivery_logs.alert_id IS '报警ID';
COMMENT ON COLUMN alert_delivery_logs.channel IS '发送渠道：email/wechat/dingtalk/sms';
COMMENT ON COLUMN alert_delivery_logs.recipient IS '接收者';
COMMENT ON COLUMN alert_delivery_logs.status IS '发送状态';
COMMENT ON COLUMN alert_delivery_logs.sent_at IS '发送时间';
COMMENT ON COLUMN alert_delivery_logs.delivered_at IS '送达时间';
COMMENT ON COLUMN alert_delivery_logs.error_message IS '错误信息';

CREATE INDEX idx_alert_delivery_logs_alert_id ON alert_delivery_logs(alert_id);
CREATE INDEX idx_alert_delivery_logs_status ON alert_delivery_logs(status);

-- ------------------------------------------------------------
-- 1.11 因子相关表
-- ------------------------------------------------------------

-- 特征集管理表 (v3.4)
CREATE TABLE IF NOT EXISTS feature_sets (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    name            VARCHAR(128) NOT NULL,
    description     TEXT,
    category        VARCHAR(32) DEFAULT 'custom',
    feature_columns JSONB NOT NULL DEFAULT '[]',
    strategy_types  JSONB DEFAULT '["ml","dl"]',
    is_public       BOOLEAN DEFAULT TRUE,
    created_by      VARCHAR(36),
    created_at      TIMESTAMP DEFAULT NOW(),
    updated_at      TIMESTAMP DEFAULT NOW()
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_feature_sets_name ON feature_sets(name);

COMMENT ON TABLE feature_sets IS '特征集管理表 — 预设因子组合，供 ML/DL 策略训练时引用';
COMMENT ON COLUMN feature_sets.category IS '分类: momentum/value/volatility/quality/volume/etf_bottom/custom';
COMMENT ON COLUMN feature_sets.feature_columns IS '因子代码列表 (JSONB array)';

-- 因子定义表
CREATE TABLE factor_definitions (
    id VARCHAR(36) PRIMARY KEY,
    factor_code VARCHAR(50) UNIQUE NOT NULL,
    factor_name VARCHAR(100) NOT NULL,
    factor_type VARCHAR(30) NOT NULL CHECK (factor_type IN ('technical', 'fundamental', 'macro', 'alternative', 'custom')),
    category VARCHAR(50),
    description TEXT,
    formula TEXT,
    parameters JSONB DEFAULT '{}'::JSONB,
    data_requirements JSONB,
    output_type VARCHAR(20) DEFAULT 'float',
    calculation_frequency VARCHAR(20) DEFAULT 'daily' CHECK (calculation_frequency IN ('minute', 'daily', 'weekly', 'monthly')),
    is_public BOOLEAN DEFAULT TRUE,
    is_active BOOLEAN DEFAULT TRUE,
    created_by VARCHAR(36) REFERENCES sys_users(id),
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

COMMENT ON TABLE factor_definitions IS '量化因子定义表';
COMMENT ON COLUMN factor_definitions.factor_code IS '因子代码（唯一标识）';
COMMENT ON COLUMN factor_definitions.factor_name IS '因子名称';
COMMENT ON COLUMN factor_definitions.factor_type IS '因子类型（技术指标、基本面、宏观、另类数据、自定义）';
COMMENT ON COLUMN factor_definitions.formula IS '因子计算公式（可以是Python表达式或函数名）';
COMMENT ON COLUMN factor_definitions.parameters IS '因子参数（JSON格式）';
COMMENT ON COLUMN factor_definitions.data_requirements IS '数据需求（JSON格式，描述计算所需的数据）';
COMMENT ON COLUMN factor_definitions.output_type IS '输出类型（float, int, bool, string）';

CREATE INDEX idx_factor_definitions_type ON factor_definitions(factor_type);
CREATE INDEX idx_factor_definitions_category ON factor_definitions(category);
CREATE INDEX idx_factor_definitions_active ON factor_definitions(is_active);

-- 数据质量检查记录表
CREATE TABLE data_quality_checks (
    id VARCHAR(36) PRIMARY KEY,
    check_type VARCHAR(50) NOT NULL,
    data_type VARCHAR(50) NOT NULL,
    check_date DATE NOT NULL,
    total_records INT NOT NULL,
    valid_records INT NOT NULL,
    invalid_records INT NOT NULL,
    missing_records INT DEFAULT 0,
    duplicate_records INT DEFAULT 0,
    check_results JSONB NOT NULL,
    status VARCHAR(20) DEFAULT 'completed',
    checked_by VARCHAR(50),
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

COMMENT ON TABLE data_quality_checks IS '数据质量检查记录表';
COMMENT ON COLUMN data_quality_checks.check_type IS '检查类型：daily/batch/adhoc';
COMMENT ON COLUMN data_quality_checks.data_type IS '数据类型：stock_daily/stock_minutes/financial';
COMMENT ON COLUMN data_quality_checks.check_date IS '检查日期';
COMMENT ON COLUMN data_quality_checks.total_records IS '总记录数';
COMMENT ON COLUMN data_quality_checks.valid_records IS '有效记录数';
COMMENT ON COLUMN data_quality_checks.invalid_records IS '无效记录数';
COMMENT ON COLUMN data_quality_checks.missing_records IS '缺失记录数';
COMMENT ON COLUMN data_quality_checks.duplicate_records IS '重复记录数';
COMMENT ON COLUMN data_quality_checks.check_results IS '检查结果（JSON格式）';
COMMENT ON COLUMN data_quality_checks.status IS '检查状态';
COMMENT ON COLUMN data_quality_checks.checked_by IS '检查人/系统';

CREATE INDEX IF NOT EXISTS idx_data_quality_checks_date ON data_quality_checks(check_date DESC);
CREATE INDEX idx_data_quality_checks_type ON data_quality_checks(data_type);

-- 数据修复记录表
CREATE TABLE data_fix_records (
    id VARCHAR(36) PRIMARY KEY,
    quality_check_id VARCHAR(36) REFERENCES data_quality_checks(id),
    data_type VARCHAR(50) NOT NULL,
    fix_date TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    fix_type VARCHAR(50) NOT NULL,
    records_fixed INT NOT NULL,
    fix_details JSONB NOT NULL,
    fix_status VARCHAR(20) DEFAULT 'completed',
    fixed_by VARCHAR(50),
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

COMMENT ON TABLE data_fix_records IS '数据修复记录表';
COMMENT ON COLUMN data_fix_records.quality_check_id IS '关联的质量检查ID';
COMMENT ON COLUMN data_fix_records.data_type IS '数据类型';
COMMENT ON COLUMN data_fix_records.fix_date IS '修复日期';
COMMENT ON COLUMN data_fix_records.fix_type IS '修复类型：missing/duplicate/invalid';
COMMENT ON COLUMN data_fix_records.records_fixed IS '修复记录数';
COMMENT ON COLUMN data_fix_records.fix_details IS '修复详情（JSON格式）';
COMMENT ON COLUMN data_fix_records.fix_status IS '修复状态';
COMMENT ON COLUMN data_fix_records.fixed_by IS '修复人/系统';

CREATE INDEX idx_data_fix_records_date ON data_fix_records(fix_date DESC);

-- 数据质量指标历史表
CREATE TABLE data_quality_issues (
    id VARCHAR(36) PRIMARY KEY,
    metric_date DATE NOT NULL,
    data_type VARCHAR(50) NOT NULL,
    metric_name VARCHAR(100) NOT NULL,
    metric_value NUMERIC(18,6) NOT NULL,
    target_value NUMERIC(18,6),
    status VARCHAR(20) DEFAULT 'normal',
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

COMMENT ON TABLE data_quality_issues IS '数据质量指标历史表';
-- ⚠️ 2026-09-19 修复：本表的 COMMENT / INDEX 原写作 `data_quality_metrics` ——
--    **该表名不存在**（dev 与 prod 均无此表）。本表由 `data_quality_metrics`
--    重命名为 `data_quality_issues` 时，下方 8 行未同步，导致整脚本在此中断。
--    已全部改为 `data_quality_issues`，索引名一并订正。
COMMENT ON COLUMN data_quality_issues.metric_date IS '指标日期';
COMMENT ON COLUMN data_quality_issues.data_type IS '数据类型';
COMMENT ON COLUMN data_quality_issues.metric_name IS '指标名称';
COMMENT ON COLUMN data_quality_issues.metric_value IS '指标值';
COMMENT ON COLUMN data_quality_issues.target_value IS '目标值';
COMMENT ON COLUMN data_quality_issues.status IS '状态：normal/warning/critical';

CREATE INDEX idx_data_quality_issues_date ON data_quality_issues(metric_date DESC);
CREATE INDEX idx_data_quality_issues_type ON data_quality_issues(data_type);

-- ------------------------------------------------------------
-- 1.12 分析相关表
-- ------------------------------------------------------------

-- 分析报告表
CREATE TABLE analysis_reports (
    id VARCHAR(36) PRIMARY KEY,
    report_type VARCHAR(50) NOT NULL CHECK (report_type IN ('daily', 'weekly', 'monthly', 'performance', 'risk', 'custom')),
    report_name VARCHAR(200) NOT NULL,
    report_config JSONB NOT NULL DEFAULT '{}'::JSONB,
    report_data JSONB,
    format VARCHAR(20) DEFAULT 'json' CHECK (format IN ('json', 'html', 'pdf', 'excel')),
    status VARCHAR(20) DEFAULT 'pending' CHECK (status IN ('pending', 'generating', 'completed', 'failed')),
    generated_by VARCHAR(36) REFERENCES sys_users(id),
    generated_at TIMESTAMPTZ,
    file_path TEXT,
    file_size BIGINT,
    is_public BOOLEAN DEFAULT FALSE,
    tags JSONB DEFAULT '[]'::JSONB,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

COMMENT ON TABLE analysis_reports IS '分析报告表';
COMMENT ON COLUMN analysis_reports.report_type IS '报告类型';
COMMENT ON COLUMN analysis_reports.report_name IS '报告名称';
COMMENT ON COLUMN analysis_reports.report_config IS '报告生成配置（JSON格式）';
COMMENT ON COLUMN analysis_reports.report_data IS '报告数据（JSON格式）';
COMMENT ON COLUMN analysis_reports.format IS '报告格式';
COMMENT ON COLUMN analysis_reports.status IS '报告生成状态';
COMMENT ON COLUMN analysis_reports.file_path IS '报告文件存储路径';
COMMENT ON COLUMN analysis_reports.file_size IS '报告文件大小（字节）';

CREATE INDEX idx_analysis_reports_type ON analysis_reports(report_type);
CREATE INDEX idx_analysis_reports_status ON analysis_reports(status);
CREATE INDEX idx_analysis_reports_created_at ON analysis_reports(created_at DESC);

-- 分析任务表
CREATE TABLE analysis_tasks (
    id VARCHAR(36) PRIMARY KEY,
    task_id VARCHAR(64) NOT NULL UNIQUE,
    task_name VARCHAR(200) NOT NULL,
    analysis_type VARCHAR(50) NOT NULL,
    parameters JSONB NOT NULL,
    status VARCHAR(20) DEFAULT 'pending',
    progress FLOAT DEFAULT 0.0,
    result JSONB,
    report_id VARCHAR(36) REFERENCES analysis_reports(id),
    error_message TEXT,
    created_by VARCHAR(36) REFERENCES sys_users(id),
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    started_at TIMESTAMPTZ,
    completed_at TIMESTAMPTZ
);

COMMENT ON TABLE analysis_tasks IS '分析任务表';
COMMENT ON COLUMN analysis_tasks.task_id IS '任务ID（唯一）';
COMMENT ON COLUMN analysis_tasks.task_name IS '任务名称';
COMMENT ON COLUMN analysis_tasks.analysis_type IS '分析类型：performance/risk/attribution';
COMMENT ON COLUMN analysis_tasks.parameters IS '分析参数（JSON格式）';
COMMENT ON COLUMN analysis_tasks.status IS '任务状态';
COMMENT ON COLUMN analysis_tasks.progress IS '进度';
COMMENT ON COLUMN analysis_tasks.result IS '分析结果（JSON格式）';
COMMENT ON COLUMN analysis_tasks.report_id IS '关联的报告ID';
COMMENT ON COLUMN analysis_tasks.error_message IS '错误信息';

CREATE INDEX IF NOT EXISTS idx_analysis_tasks_status ON analysis_tasks(status);
CREATE INDEX idx_analysis_tasks_type ON analysis_tasks(analysis_type);

-- 分析模板表
CREATE TABLE analysis_templates (
    id VARCHAR(36) PRIMARY KEY,
    template_name VARCHAR(100) NOT NULL,
    template_type VARCHAR(50) NOT NULL,
    description TEXT,
    config_template JSONB NOT NULL,
    output_format VARCHAR(20) DEFAULT 'json',
    is_public BOOLEAN DEFAULT TRUE,
    created_by VARCHAR(36) REFERENCES sys_users(id),
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

COMMENT ON TABLE analysis_templates IS '分析模板表';
COMMENT ON COLUMN analysis_templates.template_name IS '模板名称';
COMMENT ON COLUMN analysis_templates.template_type IS '模板类型';
COMMENT ON COLUMN analysis_templates.description IS '模板描述';
COMMENT ON COLUMN analysis_templates.config_template IS '配置模板（JSON格式）';
COMMENT ON COLUMN analysis_templates.output_format IS '输出格式';
COMMENT ON COLUMN analysis_templates.is_public IS '是否公开';
COMMENT ON COLUMN analysis_templates.created_by IS '创建人';

CREATE INDEX idx_analysis_templates_type ON analysis_templates(template_type);

-- 报告生成日志表
CREATE TABLE report_generation_logs (
    id VARCHAR(36) PRIMARY KEY,
    report_id VARCHAR(36) REFERENCES analysis_reports(id),
    generation_type VARCHAR(50) NOT NULL,
    status VARCHAR(20) NOT NULL,
    started_at TIMESTAMPTZ NOT NULL,
    completed_at TIMESTAMPTZ,
    duration_ms INT,
    error_message TEXT,
    generated_by VARCHAR(36) REFERENCES sys_users(id),
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

COMMENT ON TABLE report_generation_logs IS '报告生成日志表';
COMMENT ON COLUMN report_generation_logs.report_id IS '报告ID';
COMMENT ON COLUMN report_generation_logs.generation_type IS '生成类型：scheduled/manual';
COMMENT ON COLUMN report_generation_logs.status IS '生成状态';
COMMENT ON COLUMN report_generation_logs.started_at IS '开始时间';
COMMENT ON COLUMN report_generation_logs.completed_at IS '完成时间';
COMMENT ON COLUMN report_generation_logs.duration_ms IS '耗时（毫秒）';
COMMENT ON COLUMN report_generation_logs.error_message IS '错误信息';
COMMENT ON COLUMN report_generation_logs.generated_by IS '生成人';

CREATE INDEX idx_report_generation_logs_report_id ON report_generation_logs(report_id);
CREATE INDEX idx_report_generation_logs_date ON report_generation_logs(started_at DESC);

-- 分析基准表
CREATE TABLE analysis_benchmarks (
    id VARCHAR(36) PRIMARY KEY,
    benchmark_code VARCHAR(20) NOT NULL UNIQUE,
    benchmark_name VARCHAR(100) NOT NULL,
    benchmark_type VARCHAR(50) NOT NULL,
    description TEXT,
    components JSONB,
    is_active BOOLEAN DEFAULT TRUE,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

COMMENT ON TABLE analysis_benchmarks IS '分析基准表';
COMMENT ON COLUMN analysis_benchmarks.benchmark_code IS '基准代码';
COMMENT ON COLUMN analysis_benchmarks.benchmark_name IS '基准名称';
COMMENT ON COLUMN analysis_benchmarks.benchmark_type IS '基准类型：index/custom/portfolio';
COMMENT ON COLUMN analysis_benchmarks.description IS '描述';
COMMENT ON COLUMN analysis_benchmarks.components IS '成分股（JSON格式）';
COMMENT ON COLUMN analysis_benchmarks.is_active IS '是否激活';

CREATE INDEX idx_analysis_benchmarks_type ON analysis_benchmarks(benchmark_type);

-- ------------------------------------------------------------
-- 1.13 财务数据表
-- ------------------------------------------------------------

-- ==================== 财务报表（三表拆分） ====================

-- 利润表（对应 Tushare income 接口）
CREATE TABLE financial_income (
    id VARCHAR(36) PRIMARY KEY,
    ts_code VARCHAR(20) NOT NULL,
    ann_date DATE NOT NULL,
    f_ann_date DATE,
    end_date DATE NOT NULL,
    report_type VARCHAR(10),
    comp_type VARCHAR(20),
    end_type VARCHAR(10),
    basic_eps NUMERIC(12, 4),
    diluted_eps NUMERIC(12, 4),
    total_revenue NUMERIC(18, 4),
    revenue NUMERIC(18, 4),
    int_income NUMERIC(18, 4),
    prem_earned NUMERIC(18, 4),
    comm_income NUMERIC(18, 4),
    n_commis_income NUMERIC(18, 4),
    n_oth_income NUMERIC(18, 4),
    n_oth_b_income NUMERIC(18, 4),
    prem_income NUMERIC(18, 4),
    out_prem NUMERIC(18, 4),
    une_prem_reser NUMERIC(18, 4),
    reins_income NUMERIC(18, 4),
    n_sec_tb_income NUMERIC(18, 4),
    n_sec_uw_income NUMERIC(18, 4),
    n_asset_mg_income NUMERIC(18, 4),
    oth_b_income NUMERIC(18, 4),
    fv_value_chg_gain NUMERIC(18, 4),
    invest_income NUMERIC(18, 4),
    ass_invest_income NUMERIC(18, 4),
    forex_gain NUMERIC(18, 4),
    total_cogs NUMERIC(18, 4),
    oper_cost NUMERIC(18, 4),
    int_exp NUMERIC(18, 4),
    comm_exp NUMERIC(18, 4),
    biz_tax_surchg NUMERIC(18, 4),
    sell_exp NUMERIC(18, 4),
    admin_exp NUMERIC(18, 4),
    fin_exp NUMERIC(18, 4),
    fin_exp_int_exp NUMERIC(18, 4),
    fin_exp_int_inc NUMERIC(18, 4),
    assets_impair_loss NUMERIC(18, 4),
    credit_impa_loss NUMERIC(18, 4),
    rd_exp NUMERIC(18, 4),
    prem_refund NUMERIC(18, 4),
    compens_payout NUMERIC(18, 4),
    reser_insur_liab NUMERIC(18, 4),
    div_payt NUMERIC(18, 4),
    reins_exp NUMERIC(18, 4),
    oper_exp NUMERIC(18, 4),
    compens_payout_refu NUMERIC(18, 4),
    insur_reser_refu NUMERIC(18, 4),
    reins_cost_refund NUMERIC(18, 4),
    other_bus_cost NUMERIC(18, 4),
    operate_profit NUMERIC(18, 4),
    non_oper_income NUMERIC(18, 4),
    non_oper_exp NUMERIC(18, 4),
    nca_disploss NUMERIC(18, 4),
    total_profit NUMERIC(18, 4),
    income_tax NUMERIC(18, 4),
    n_income NUMERIC(18, 4),
    n_income_attr_p NUMERIC(18, 4),
    minority_gain NUMERIC(18, 4),
    oth_compr_income NUMERIC(18, 4),
    t_compr_income NUMERIC(18, 4),
    compr_inc_attr_p NUMERIC(18, 4),
    compr_inc_attr_m_s NUMERIC(18, 4),
    ebit NUMERIC(18, 4),
    ebitda NUMERIC(18, 4),
    insurance_exp NUMERIC(18, 4),
    undist_profit NUMERIC(18, 4),
    distable_profit NUMERIC(18, 4),
    transfer_surplus_rese NUMERIC(18, 4),
    withdr_oth_ersu NUMERIC(18, 4),
    workers_welfare NUMERIC(18, 4),
    prfshare_payable_dvd NUMERIC(18, 4),
    comshare_payable_dvd NUMERIC(18, 4),
    oth_income NUMERIC(18, 4),
    asset_disp_income NUMERIC(18, 4),
    continued_net_profit NUMERIC(18, 4),
    end_net_profit NUMERIC(18, 4),
    update_flag VARCHAR(10),
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_financial_income_code_date ON financial_income(ts_code, ann_date);
CREATE INDEX IF NOT EXISTS idx_financial_income_end_date ON financial_income(end_date);

-- 资产负债表（对应 Tushare balancesheet 接口）
CREATE TABLE financial_balance (
    id VARCHAR(36) PRIMARY KEY,
    ts_code VARCHAR(20) NOT NULL,
    ann_date DATE NOT NULL,
    f_ann_date DATE,
    end_date DATE NOT NULL,
    report_type VARCHAR(10),
    comp_type VARCHAR(20),
    end_type VARCHAR(10),
    total_share NUMERIC(18, 4),
    cap_rese NUMERIC(18, 4),
    surplus_rese NUMERIC(18, 4),
    undistr_porfit NUMERIC(18, 4),
    money_cap NUMERIC(18, 4),
    trad_asset NUMERIC(18, 4),
    notes_receiv NUMERIC(18, 4),
    accounts_receiv NUMERIC(18, 4),
    oth_receiv NUMERIC(18, 4),
    prepayment NUMERIC(18, 4),
    inventories NUMERIC(18, 4),
    total_cur_assets NUMERIC(18, 4),
    fa_avail_for_sale NUMERIC(18, 4),
    htm_invest NUMERIC(18, 4),
    lt_eqt_invest NUMERIC(18, 4),
    invest_real_estate NUMERIC(18, 4),
    fix_assets NUMERIC(18, 4),
    cip NUMERIC(18, 4),
    intan_assets NUMERIC(18, 4),
    r_and_d NUMERIC(18, 4),
    goodwill NUMERIC(18, 4),
    lt_amor_exp NUMERIC(18, 4),
    defer_tax_assets NUMERIC(18, 4),
    use_right_assets NUMERIC(18, 4),
    contract_assets NUMERIC(18, 4),
    total_nca NUMERIC(18, 4),
    total_assets NUMERIC(18, 4),
    lt_borr NUMERIC(18, 4),
    st_borr NUMERIC(18, 4),
    notes_payable NUMERIC(18, 4),
    acct_payable NUMERIC(18, 4),
    adv_receipts NUMERIC(18, 4),
    payroll_payable NUMERIC(18, 4),
    taxes_payable NUMERIC(18, 4),
    int_payable NUMERIC(18, 4),
    div_payable NUMERIC(18, 4),
    oth_payable NUMERIC(18, 4),
    total_cur_liab NUMERIC(18, 4),
    bond_payable NUMERIC(18, 4),
    lt_payable NUMERIC(18, 4),
    defer_tax_liab NUMERIC(18, 4),
    lease_liab NUMERIC(18, 4),
    contract_liab NUMERIC(18, 4),
    total_ncl NUMERIC(18, 4),
    total_liab NUMERIC(18, 4),
    treasury_share NUMERIC(18, 4),
    minority_int NUMERIC(18, 4),
    total_hldr_eqy_exc_min_int NUMERIC(18, 4),
    total_hldr_eqy_inc_min_int NUMERIC(18, 4),
    total_liab_hldr_eqy NUMERIC(18, 4),
    update_flag VARCHAR(10),
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_financial_balance_code_date ON financial_balance(ts_code, ann_date);
CREATE INDEX IF NOT EXISTS idx_financial_balance_end_date ON financial_balance(end_date);

-- 现金流量表（对应 Tushare cashflow 接口）
CREATE TABLE financial_cashflow (
    id VARCHAR(36) PRIMARY KEY,
    ts_code VARCHAR(20) NOT NULL,
    ann_date DATE NOT NULL,
    f_ann_date DATE,
    end_date DATE NOT NULL,
    report_type VARCHAR(10),
    comp_type VARCHAR(20),
    end_type VARCHAR(10),
    net_profit NUMERIC(18, 4),
    c_fr_sale_sg NUMERIC(18, 4),
    recp_tax_rends NUMERIC(18, 4),
    c_fr_oth_operate_a NUMERIC(18, 4),
    c_inf_fr_operate_a NUMERIC(18, 4),
    c_paid_goods_s NUMERIC(18, 4),
    c_paid_to_for_empl NUMERIC(18, 4),
    c_paid_for_taxes NUMERIC(18, 4),
    oth_cash_pay_oper_act NUMERIC(18, 4),
    st_cash_out_act NUMERIC(18, 4),
    n_cashflow_act NUMERIC(18, 4),
    c_disp_withdrwl_invest NUMERIC(18, 4),
    c_recp_return_invest NUMERIC(18, 4),
    n_recp_disp_fiolta NUMERIC(18, 4),
    stot_inflows_inv_act NUMERIC(18, 4),
    c_pay_acq_const_fiolta NUMERIC(18, 4),
    c_paid_invest NUMERIC(18, 4),
    stot_out_inv_act NUMERIC(18, 4),
    n_cashflow_inv_act NUMERIC(18, 4),
    c_recp_borrow NUMERIC(18, 4),
    proc_issue_bonds NUMERIC(18, 4),
    c_recp_cap_contrib NUMERIC(18, 4),
    stot_cash_in_fnc_act NUMERIC(18, 4),
    c_prepay_amt_borr NUMERIC(18, 4),
    c_pay_dist_dpcp_int_exp NUMERIC(18, 4),
    oth_cashpay_ral_fnc_act NUMERIC(18, 4),
    stot_cashout_fnc_act NUMERIC(18, 4),
    n_cash_flows_fnc_act NUMERIC(18, 4),
    free_cashflow NUMERIC(18, 4),
    eff_fx_flu_cash NUMERIC(18, 4),
    n_incr_cash_cash_equ NUMERIC(18, 4),
    c_cash_equ_beg_period NUMERIC(18, 4),
    c_cash_equ_end_period NUMERIC(18, 4),
    prov_depr_assets NUMERIC(18, 4),
    depr_fa_coga_dpba NUMERIC(18, 4),
    amort_intang_assets NUMERIC(18, 4),
    loss_disp_fiolta NUMERIC(18, 4),
    invest_loss NUMERIC(18, 4),
    decr_inventories NUMERIC(18, 4),
    im_net_cashflow_oper_act NUMERIC(18, 4),
    update_flag VARCHAR(10),
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_financial_cashflow_code_date ON financial_cashflow(ts_code, ann_date);
CREATE INDEX IF NOT EXISTS idx_financial_cashflow_end_date ON financial_cashflow(end_date);

COMMENT ON TABLE financial_income IS '上市公司利润表数据（对应 Tushare income 接口）';
COMMENT ON COLUMN financial_income.ts_code IS '股票代码';
COMMENT ON COLUMN financial_income.ann_date IS '公告日期';
COMMENT ON COLUMN financial_income.f_ann_date IS '实际公告日期';
COMMENT ON COLUMN financial_income.end_date IS '报告期截止日期';
COMMENT ON COLUMN financial_income.report_type IS '报告类型：Q1-一季报，S1-半年报，Q3-三季报，A-年报';
COMMENT ON COLUMN financial_income.comp_type IS '公司类型：1一般工商业，2银行，3保险，4证券';
COMMENT ON COLUMN financial_income.end_type IS '报告期类型';
COMMENT ON COLUMN financial_income.basic_eps IS '基本每股收益';
COMMENT ON COLUMN financial_income.diluted_eps IS '稀释每股收益';
COMMENT ON COLUMN financial_income.total_revenue IS '营业总收入';
COMMENT ON COLUMN financial_income.revenue IS '营业收入';
COMMENT ON COLUMN financial_income.int_income IS '利息收入';
COMMENT ON COLUMN financial_income.prem_earned IS '已赚保费';
COMMENT ON COLUMN financial_income.comm_income IS '手续费及佣金收入';
COMMENT ON COLUMN financial_income.n_commis_income IS '手续费及佣金净收入';
COMMENT ON COLUMN financial_income.n_oth_income IS '其他经营净收益';
COMMENT ON COLUMN financial_income.n_oth_b_income IS '其他业务净收益';
COMMENT ON COLUMN financial_income.prem_income IS '保险业务收入';
COMMENT ON COLUMN financial_income.out_prem IS '分出保费';
COMMENT ON COLUMN financial_income.une_prem_reser IS '提取未到期责任准备金';
COMMENT ON COLUMN financial_income.reins_income IS '分保费收入';
COMMENT ON COLUMN financial_income.n_sec_tb_income IS '代理买卖证券业务净收入';
COMMENT ON COLUMN financial_income.n_sec_uw_income IS '证券承销业务净收入';
COMMENT ON COLUMN financial_income.n_asset_mg_income IS '受托客户资产管理业务净收入';
COMMENT ON COLUMN financial_income.oth_b_income IS '其他业务收入';
COMMENT ON COLUMN financial_income.fv_value_chg_gain IS '公允价值变动净收益';
COMMENT ON COLUMN financial_income.invest_income IS '投资净收益';
COMMENT ON COLUMN financial_income.ass_invest_income IS '对联营企业和合营企业的投资收益';
COMMENT ON COLUMN financial_income.forex_gain IS '汇兑净收益';
COMMENT ON COLUMN financial_income.total_cogs IS '营业总成本';
COMMENT ON COLUMN financial_income.oper_cost IS '营业成本';
COMMENT ON COLUMN financial_income.int_exp IS '利息支出';
COMMENT ON COLUMN financial_income.comm_exp IS '手续费及佣金支出';
COMMENT ON COLUMN financial_income.biz_tax_surchg IS '营业税金及附加';
COMMENT ON COLUMN financial_income.sell_exp IS '销售费用';
COMMENT ON COLUMN financial_income.admin_exp IS '管理费用';
COMMENT ON COLUMN financial_income.fin_exp IS '财务费用';
COMMENT ON COLUMN financial_income.fin_exp_int_exp IS '财务费用：利息费用';
COMMENT ON COLUMN financial_income.fin_exp_int_inc IS '财务费用：利息收入';
COMMENT ON COLUMN financial_income.assets_impair_loss IS '资产减值损失';
COMMENT ON COLUMN financial_income.credit_impa_loss IS '信用减值损失';
COMMENT ON COLUMN financial_income.rd_exp IS '研发费用';
COMMENT ON COLUMN financial_income.prem_refund IS '退保金';
COMMENT ON COLUMN financial_income.operate_profit IS '营业利润';
COMMENT ON COLUMN financial_income.non_oper_income IS '营业外收入';
COMMENT ON COLUMN financial_income.non_oper_exp IS '营业外支出';
COMMENT ON COLUMN financial_income.total_profit IS '利润总额';
COMMENT ON COLUMN financial_income.income_tax IS '所得税费用';
COMMENT ON COLUMN financial_income.n_income IS '净利润（含少数股东损益）';
COMMENT ON COLUMN financial_income.n_income_attr_p IS '净利润（不含少数股东损益）';
COMMENT ON COLUMN financial_income.minority_gain IS '少数股东损益';
COMMENT ON COLUMN financial_income.ebit IS '息税前利润';
COMMENT ON COLUMN financial_income.ebitda IS '息税折旧摊销前利润';
COMMENT ON COLUMN financial_income.oth_income IS '其他收益';
COMMENT ON COLUMN financial_income.asset_disp_income IS '资产处置收益';
COMMENT ON COLUMN financial_income.update_flag IS '更新标识';
COMMENT ON COLUMN financial_income.created_at IS '创建时间';
COMMENT ON COLUMN financial_income.updated_at IS '更新时间';

COMMENT ON TABLE financial_balance IS '上市公司资产负债表数据（对应 Tushare balancesheet 接口）';
COMMENT ON COLUMN financial_balance.ts_code IS '股票代码';
COMMENT ON COLUMN financial_balance.ann_date IS '公告日期';
COMMENT ON COLUMN financial_balance.f_ann_date IS '实际公告日期';
COMMENT ON COLUMN financial_balance.end_date IS '报告期截止日期';
COMMENT ON COLUMN financial_balance.report_type IS '报告类型：Q1/S1/Q3/A';
COMMENT ON COLUMN financial_balance.comp_type IS '公司类型：1一般工商业，2银行，3保险，4证券';
COMMENT ON COLUMN financial_balance.end_type IS '报告期类型';
COMMENT ON COLUMN financial_balance.total_share IS '期末总股本';
COMMENT ON COLUMN financial_balance.cap_rese IS '资本公积金';
COMMENT ON COLUMN financial_balance.surplus_rese IS '盈余公积金';
COMMENT ON COLUMN financial_balance.undistr_porfit IS '未分配利润';
COMMENT ON COLUMN financial_balance.money_cap IS '货币资金';
COMMENT ON COLUMN financial_balance.trad_asset IS '交易性金融资产';
COMMENT ON COLUMN financial_balance.notes_receiv IS '应收票据';
COMMENT ON COLUMN financial_balance.accounts_receiv IS '应收账款';
COMMENT ON COLUMN financial_balance.oth_receiv IS '其他应收款';
COMMENT ON COLUMN financial_balance.inventories IS '存货';
COMMENT ON COLUMN financial_balance.total_cur_assets IS '流动资产合计';
COMMENT ON COLUMN financial_balance.fa_avail_for_sale IS '可供出售金融资产';
COMMENT ON COLUMN financial_balance.htm_invest IS '持有至到期投资';
COMMENT ON COLUMN financial_balance.lt_eqt_invest IS '长期股权投资';
COMMENT ON COLUMN financial_balance.fix_assets IS '固定资产';
COMMENT ON COLUMN financial_balance.cip IS '在建工程';
COMMENT ON COLUMN financial_balance.intan_assets IS '无形资产';
COMMENT ON COLUMN financial_balance.goodwill IS '商誉';
COMMENT ON COLUMN financial_balance.defer_tax_assets IS '递延所得税资产';
COMMENT ON COLUMN financial_balance.use_right_assets IS '使用权资产';
COMMENT ON COLUMN financial_balance.total_nca IS '非流动资产合计';
COMMENT ON COLUMN financial_balance.total_assets IS '资产总计';
COMMENT ON COLUMN financial_balance.lt_borr IS '长期借款';
COMMENT ON COLUMN financial_balance.st_borr IS '短期借款';
COMMENT ON COLUMN financial_balance.notes_payable IS '应付票据';
COMMENT ON COLUMN financial_balance.acct_payable IS '应付账款';
COMMENT ON COLUMN financial_balance.payroll_payable IS '应付职工薪酬';
COMMENT ON COLUMN financial_balance.taxes_payable IS '应交税费';
COMMENT ON COLUMN financial_balance.total_cur_liab IS '流动负债合计';
COMMENT ON COLUMN financial_balance.bond_payable IS '应付债券';
COMMENT ON COLUMN financial_balance.defer_tax_liab IS '递延所得税负债';
COMMENT ON COLUMN financial_balance.lease_liab IS '租赁负债';
COMMENT ON COLUMN financial_balance.contract_liab IS '合同负债';
COMMENT ON COLUMN financial_balance.total_ncl IS '非流动负债合计';
COMMENT ON COLUMN financial_balance.total_liab IS '负债合计';
COMMENT ON COLUMN financial_balance.minority_int IS '少数股东权益';
COMMENT ON COLUMN financial_balance.total_hldr_eqy_exc_min_int IS '股东权益合计（不含少数股东）';
COMMENT ON COLUMN financial_balance.total_hldr_eqy_inc_min_int IS '股东权益合计（含少数股东）';
COMMENT ON COLUMN financial_balance.total_liab_hldr_eqy IS '负债及股东权益总计';
COMMENT ON COLUMN financial_balance.update_flag IS '更新标识';
COMMENT ON COLUMN financial_balance.created_at IS '创建时间';
COMMENT ON COLUMN financial_balance.updated_at IS '更新时间';

COMMENT ON TABLE financial_cashflow IS '上市公司现金流量表数据（对应 Tushare cashflow 接口）';
COMMENT ON COLUMN financial_cashflow.ts_code IS '股票代码';
COMMENT ON COLUMN financial_cashflow.ann_date IS '公告日期';
COMMENT ON COLUMN financial_cashflow.f_ann_date IS '实际公告日期';
COMMENT ON COLUMN financial_cashflow.end_date IS '报告期截止日期';
COMMENT ON COLUMN financial_cashflow.report_type IS '报告类型：Q1/S1/Q3/A';
COMMENT ON COLUMN financial_cashflow.comp_type IS '公司类型：1一般工商业，2银行，3保险，4证券';
COMMENT ON COLUMN financial_cashflow.end_type IS '报告期类型';
COMMENT ON COLUMN financial_cashflow.net_profit IS '净利润';
COMMENT ON COLUMN financial_cashflow.c_fr_sale_sg IS '销售商品、提供劳务收到的现金';
COMMENT ON COLUMN financial_cashflow.c_inf_fr_operate_a IS '经营活动现金流入小计';
COMMENT ON COLUMN financial_cashflow.c_paid_goods_s IS '购买商品、接受劳务支付的现金';
COMMENT ON COLUMN financial_cashflow.st_cash_out_act IS '经营活动现金流出小计';
COMMENT ON COLUMN financial_cashflow.n_cashflow_act IS '经营活动产生的现金流量净额';
COMMENT ON COLUMN financial_cashflow.c_disp_withdrwl_invest IS '收回投资收到的现金';
COMMENT ON COLUMN financial_cashflow.stot_inflows_inv_act IS '投资活动现金流入小计';
COMMENT ON COLUMN financial_cashflow.c_paid_invest IS '投资支付的现金';
COMMENT ON COLUMN financial_cashflow.stot_out_inv_act IS '投资活动现金流出小计';
COMMENT ON COLUMN financial_cashflow.n_cashflow_inv_act IS '投资活动产生的现金流量净额';
COMMENT ON COLUMN financial_cashflow.c_recp_borrow IS '取得借款收到的现金';
COMMENT ON COLUMN financial_cashflow.stot_cash_in_fnc_act IS '筹资活动现金流入小计';
COMMENT ON COLUMN financial_cashflow.c_prepay_amt_borr IS '偿还债务支付的现金';
COMMENT ON COLUMN financial_cashflow.stot_cashout_fnc_act IS '筹资活动现金流出小计';
COMMENT ON COLUMN financial_cashflow.n_cash_flows_fnc_act IS '筹资活动产生的现金流量净额';
COMMENT ON COLUMN financial_cashflow.free_cashflow IS '企业自由现金流量';
COMMENT ON COLUMN financial_cashflow.eff_fx_flu_cash IS '汇率变动对现金的影响';
COMMENT ON COLUMN financial_cashflow.n_incr_cash_cash_equ IS '现金及现金等价物净增加额';
COMMENT ON COLUMN financial_cashflow.c_cash_equ_beg_period IS '期初现金及现金等价物余额';
COMMENT ON COLUMN financial_cashflow.c_cash_equ_end_period IS '期末现金及现金等价物余额';
COMMENT ON COLUMN financial_cashflow.im_net_cashflow_oper_act IS '经营活动净现金流（间接法）';
COMMENT ON COLUMN financial_cashflow.update_flag IS '更新标识';
COMMENT ON COLUMN financial_cashflow.created_at IS '创建时间';
COMMENT ON COLUMN financial_cashflow.updated_at IS '更新时间';
-- 数据迁移（执行后删除旧表）
-- INSERT INTO financial_income (id, ts_code, ann_date, f_ann_date, end_date, report_type, comp_type, end_type, basic_eps, diluted_eps, total_revenue, revenue, int_income, prem_earned, comm_income, n_commis_income, n_oth_income, n_oth_b_income, prem_income, out_prem, une_prem_reser, reins_income, n_sec_tb_income, n_sec_uw_income, n_asset_mg_income, oth_b_income, fv_value_chg_gain, invest_income, ass_invest_income, forex_gain, total_cogs, oper_cost, int_exp, comm_exp, biz_tax_surchg, sell_exp, admin_exp, fin_exp, assets_impair_loss, prem_refund, compens_payout, reser_insur_liab, div_payt, reins_exp, oper_exp, compens_payout_refu, insur_reser_refu, reins_cost_refund, other_bus_cost, operate_profit, non_oper_income, non_oper_exp, nca_disploss, total_profit, income_tax, n_income, n_income_attr_p, minority_gain, oth_compr_income, t_compr_income, compr_inc_attr_p, compr_inc_attr_m_s, ebit, ebitda, insurance_exp, undist_profit, distable_profit, update_flag, created_at, updated_at) SELECT id, ts_code, ann_date, f_ann_date, end_date, report_type, comp_type, null, basic_eps, diluted_eps, total_revenue, revenue, int_income, prem_earned, comm_income, n_commis_income, n_oth_income, n_oth_b_income, prem_income, out_prem, une_prem_reser, reins_income, n_sec_tb_income, n_sec_uw_income, n_asset_mg_income, oth_b_income, fv_value_chg_gain, invest_income, ass_invest_income, forex_gain, total_cogs, oper_cost, int_exp, comm_exp, biz_tax_surchg, sell_exp, admin_exp, fin_exp, assets_impair_loss, prem_refund, compens_payout, reser_insur_liab, div_payt, reins_exp, oper_exp, null, null, null, null, operate_profit, non_oper_income, non_oper_exp, nca_disploss, total_profit, income_tax, n_income, n_income_attr_p, minority_gain, oth_compr_income, t_compr_income, compr_inc_attr_p, compr_inc_attr_m_s, ebit, ebitda, insurance_exp, undist_profit, distable_profit, update_flag, created_at, updated_at FROM financial_statements WHERE report_type = 'income';
-- INSERT INTO financial_balance ... WHERE report_type = 'balance';
-- INSERT INTO financial_cashflow ... WHERE report_type = 'cashflow';
-- DROP TABLE IF EXISTS financial_statements;



-- ------------------------------------------------------------
-- 1.14 指数相关表
-- ------------------------------------------------------------

-- 指数基本信息表
CREATE TABLE index_basic (
    ts_code VARCHAR(20) PRIMARY KEY,
    name VARCHAR(100) NOT NULL,
    fullname VARCHAR(200),
    market VARCHAR(20),
    publisher VARCHAR(100),
    index_type VARCHAR(50),
    category VARCHAR(50),
    base_date DATE,
    base_point NUMERIC(12, 2),
    list_date DATE,
    weight_rule VARCHAR(100),
    "desc" VARCHAR(500),
    exp_date DATE,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

COMMENT ON TABLE index_basic IS '指数基本信息表';
COMMENT ON COLUMN index_basic.ts_code IS '指数代码';
COMMENT ON COLUMN index_basic.name IS '指数简称';
COMMENT ON COLUMN index_basic.fullname IS '指数全称';
COMMENT ON COLUMN index_basic.market IS '市场（SSE/SZSE）';
COMMENT ON COLUMN index_basic.publisher IS '发布方';
COMMENT ON COLUMN index_basic.index_type IS '指数类型';
COMMENT ON COLUMN index_basic.category IS '指数类别';
COMMENT ON COLUMN index_basic.base_date IS '基期';
COMMENT ON COLUMN index_basic.base_point IS '基点';
COMMENT ON COLUMN index_basic.list_date IS '发布日期';
COMMENT ON COLUMN index_basic.weight_rule IS '加权方式';
COMMENT ON COLUMN index_basic.desc IS '指数描述';
COMMENT ON COLUMN index_basic.exp_date IS '终止日期';

-- ------------------------------------------------------------
-- 1.15 工作流管理表
-- ------------------------------------------------------------

-- 工作流任务表
CREATE TABLE workflow_tasks (
    id VARCHAR(36) PRIMARY KEY,
    workflow_id VARCHAR(36) NOT NULL,
    task_id VARCHAR(36) NOT NULL,
    task_name VARCHAR(100) NOT NULL,
    task_type VARCHAR(50) NOT NULL,
    status VARCHAR(20) DEFAULT 'pending' CHECK (status IN ('pending', 'running', 'completed', 'failed', 'cancelled')),
    dependencies JSONB DEFAULT '[]'::JSONB,
    parameters JSONB NOT NULL,
    result JSONB,
    error_message TEXT,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    started_at TIMESTAMPTZ,
    completed_at TIMESTAMPTZ,
    UNIQUE (workflow_id, task_id)
);

COMMENT ON TABLE workflow_tasks IS '工作流任务表';
COMMENT ON COLUMN workflow_tasks.workflow_id IS '工作流ID';
COMMENT ON COLUMN workflow_tasks.task_id IS '任务ID';
COMMENT ON COLUMN workflow_tasks.task_name IS '任务名称';
COMMENT ON COLUMN workflow_tasks.task_type IS '任务类型';
COMMENT ON COLUMN workflow_tasks.status IS '任务状态';
COMMENT ON COLUMN workflow_tasks.dependencies IS '依赖任务（JSON数组）';
COMMENT ON COLUMN workflow_tasks.parameters IS '任务参数（JSON格式）';
COMMENT ON COLUMN workflow_tasks.result IS '任务结果（JSON格式）';
COMMENT ON COLUMN workflow_tasks.error_message IS '错误信息';

CREATE INDEX IF NOT EXISTS idx_workflow_tasks_workflow_id ON workflow_tasks(workflow_id);
CREATE INDEX idx_workflow_tasks_status ON workflow_tasks(status);

-- 工作流执行日志表
CREATE TABLE workflow_logs (
    id VARCHAR(36) PRIMARY KEY,
    workflow_id VARCHAR(36) NOT NULL,
    execution_id VARCHAR(36) NOT NULL,
    workflow_name VARCHAR(100) NOT NULL,
    status VARCHAR(20) NOT NULL,
    started_at TIMESTAMPTZ NOT NULL,
    completed_at TIMESTAMPTZ,
    duration_ms INT,
    execution_context JSONB,
    error_message TEXT,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

COMMENT ON TABLE workflow_logs IS '工作流执行日志表';
COMMENT ON COLUMN workflow_logs.workflow_id IS '工作流ID';
COMMENT ON COLUMN workflow_logs.execution_id IS '执行ID';
COMMENT ON COLUMN workflow_logs.workflow_name IS '工作流名称';
COMMENT ON COLUMN workflow_logs.status IS '执行状态';
COMMENT ON COLUMN workflow_logs.started_at IS '开始时间';
COMMENT ON COLUMN workflow_logs.completed_at IS '完成时间';
COMMENT ON COLUMN workflow_logs.duration_ms IS '耗时（毫秒）';
COMMENT ON COLUMN workflow_logs.execution_context IS '执行上下文（JSON格式）';
COMMENT ON COLUMN workflow_logs.error_message IS '错误信息';

CREATE INDEX IF NOT EXISTS idx_workflow_logs_workflow_id ON workflow_logs(workflow_id);
CREATE INDEX idx_workflow_logs_execution_id ON workflow_logs(execution_id);
CREATE INDEX idx_workflow_logs_date ON workflow_logs(started_at DESC);

-- 文件附件表
CREATE TABLE file_attachments (
    id VARCHAR(36) PRIMARY KEY,
    file_id VARCHAR(36) NOT NULL UNIQUE,
    file_name VARCHAR(200) NOT NULL,
    file_type VARCHAR(50) NOT NULL,
    file_size BIGINT NOT NULL,
    storage_path TEXT NOT NULL,
    mime_type VARCHAR(100),
    reference_type VARCHAR(50) NOT NULL,
    reference_id VARCHAR(100) NOT NULL,
    uploaded_by VARCHAR(36) REFERENCES sys_users(id),
    upload_date TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    description TEXT,
    metainfo JSONB,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

COMMENT ON TABLE file_attachments IS '文件附件表';
COMMENT ON COLUMN file_attachments.file_id IS '文件ID（UUID）';
COMMENT ON COLUMN file_attachments.file_name IS '文件名';
COMMENT ON COLUMN file_attachments.file_type IS '文件类型：report/data/strategy/log';
COMMENT ON COLUMN file_attachments.file_size IS '文件大小（字节）';
COMMENT ON COLUMN file_attachments.storage_path IS '存储路径';
COMMENT ON COLUMN file_attachments.mime_type IS 'MIME类型';
COMMENT ON COLUMN file_attachments.reference_type IS '关联类型';
COMMENT ON COLUMN file_attachments.reference_id IS '关联ID';
COMMENT ON COLUMN file_attachments.uploaded_by IS '上传人';
COMMENT ON COLUMN file_attachments.upload_date IS '上传日期';
COMMENT ON COLUMN file_attachments.description IS '描述';
COMMENT ON COLUMN file_attachments.metainfo IS '元数据（JSON格式）';

CREATE INDEX IF NOT EXISTS idx_file_attachments_reference ON file_attachments(reference_type, reference_id);
CREATE INDEX idx_file_attachments_upload_date ON file_attachments(upload_date DESC);

-- ------------------------------------------------------------
-- 1.16 因子研究任务表（补充完整）
-- ------------------------------------------------------------

CREATE TABLE factor_research (
    -- 基础信息
    id VARCHAR(36) PRIMARY KEY,
    research_id VARCHAR(64) NOT NULL UNIQUE,
    research_name VARCHAR(200) NOT NULL,

    -- 因子信息
    factor_code VARCHAR(50) NOT NULL,
    factor_name VARCHAR(100) NOT NULL,
    factor_definition JSONB,
    factor_category VARCHAR(50),

    -- 研究参数
    universe JSONB,
    start_date DATE,
    end_date DATE,
    parameters JSONB,
    analysis_type VARCHAR(50) DEFAULT 'ic_analysis',

    -- 研究状态和进度
    status VARCHAR(20) NOT NULL DEFAULT 'pending',
    progress FLOAT DEFAULT 0.0,
    calculated_count INTEGER DEFAULT 0,
    total_stocks INTEGER DEFAULT 0,

    -- 研究结果
    result JSONB,
    summary JSONB,
    report JSONB,

    -- 错误信息
    error_message TEXT,
    error_stack TEXT,

    -- 性能指标（从结果中提取的常用指标，便于查询）
    ic_mean DECIMAL(10, 4),
    ic_ir DECIMAL(10, 4),
    top_minus_bottom DECIMAL(10, 4),
    sharpe_ratio DECIMAL(10, 4),

    -- 用户和上下文
    user_id VARCHAR(36),
    created_by VARCHAR(36),
    updated_by VARCHAR(36),

    -- 时间戳
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP NOT NULL,
    started_at TIMESTAMP WITH TIME ZONE,
    completed_at TIMESTAMP WITH TIME ZONE,
    estimated_completion_at TIMESTAMP WITH TIME ZONE
);

COMMENT ON TABLE factor_research IS '因子研究任务表';
COMMENT ON COLUMN factor_research.id IS '主键ID';
COMMENT ON COLUMN factor_research.research_id IS '研究任务ID';
COMMENT ON COLUMN factor_research.research_name IS '研究任务名称';
COMMENT ON COLUMN factor_research.factor_code IS '因子代码（与 factor_definitions.factor_code 对应，唯一标识如 PE、ROE）';
COMMENT ON COLUMN factor_research.factor_name IS '因子名称（显示名，如市盈率、净资产收益率）';
COMMENT ON COLUMN factor_research.factor_definition IS '因子定义（JSON格式）';
COMMENT ON COLUMN factor_research.factor_category IS '因子类别：value, quality, momentum, volatility, size, etc.';
COMMENT ON COLUMN factor_research.universe IS '股票池（JSON数组格式）';
COMMENT ON COLUMN factor_research.start_date IS '开始日期';
COMMENT ON COLUMN factor_research.end_date IS '结束日期';
COMMENT ON COLUMN factor_research.parameters IS '研究参数（JSON格式）';
COMMENT ON COLUMN factor_research.analysis_type IS '分析类型：ic_analysis, quantile_analysis, correlation_analysis';
COMMENT ON COLUMN factor_research.status IS '状态：pending, running, completed, failed, cancelled';
COMMENT ON COLUMN factor_research.progress IS '进度（0-1）';
COMMENT ON COLUMN factor_research.calculated_count IS '已计算股票数量';
COMMENT ON COLUMN factor_research.total_stocks IS '总股票数量';
COMMENT ON COLUMN factor_research.result IS '研究结果（JSON格式）';
COMMENT ON COLUMN factor_research.summary IS '研究总结（JSON格式）';
COMMENT ON COLUMN factor_research.report IS '详细报告（JSON格式）';
COMMENT ON COLUMN factor_research.error_message IS '错误信息';

-- ============================================================================
-- 模型训练任务表（2026-08：LightGBM 模型训练结果闭环，见 training_service）
-- ============================================================================
CREATE TABLE model_trainings (
    id VARCHAR(36) PRIMARY KEY,
    task_id VARCHAR(64) NOT NULL UNIQUE,
    status VARCHAR(20) NOT NULL DEFAULT 'pending',
    progress FLOAT DEFAULT 0.0,
    label_N INTEGER,
    label_X FLOAT,
    label_Y FLOAT,
    lgb_params JSONB,
    feature_set_ids JSONB,
    feature_codes JSONB,
    etf_pool JSONB,
    -- 结果
    result JSONB,
    model_path TEXT,
    auc_val FLOAT,
    auc_test FLOAT,
    threshold FLOAT,
    n_samples INTEGER,
    test_signals INTEGER,
    test_win_rate FLOAT,
    feature_importance JSONB,
    error_message TEXT,
    user_id VARCHAR(36),
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP NOT NULL,
    started_at TIMESTAMP WITH TIME ZONE,
    completed_at TIMESTAMP WITH TIME ZONE
);

COMMENT ON TABLE model_trainings IS '模型训练任务表（LightGBM ETF 底部策略离线训练）';
COMMENT ON COLUMN model_trainings.task_id IS '训练任务ID（对外暴露）';
COMMENT ON COLUMN model_trainings.status IS '状态：pending, running, completed, failed';
COMMENT ON COLUMN model_trainings.progress IS '进度（0-1）';
COMMENT ON COLUMN model_trainings.result IS '训练结果摘要（JSON，含模型路径/指标）';
COMMENT ON COLUMN model_trainings.model_path IS '保存的模型文件路径';
COMMENT ON COLUMN model_trainings.auc_val IS '验证集 AUC';
COMMENT ON COLUMN model_trainings.auc_test IS '测试集 AUC';
COMMENT ON COLUMN model_trainings.threshold IS '优化后的预测阈值';
COMMENT ON COLUMN model_trainings.n_samples IS '训练样本数';
COMMENT ON COLUMN model_trainings.test_signals IS '测试集信号数';
COMMENT ON COLUMN model_trainings.test_win_rate IS '测试集胜率';
COMMENT ON COLUMN model_trainings.feature_importance IS '特征重要性（JSON）';
COMMENT ON COLUMN factor_research.error_stack IS '错误堆栈';
COMMENT ON COLUMN factor_research.ic_mean IS 'IC均值';
COMMENT ON COLUMN factor_research.ic_ir IS 'IC信息比率';
COMMENT ON COLUMN factor_research.top_minus_bottom IS '多空收益差';
COMMENT ON COLUMN factor_research.sharpe_ratio IS '夏普比率';
COMMENT ON COLUMN factor_research.user_id IS '用户ID';
COMMENT ON COLUMN factor_research.created_by IS '创建人ID';
COMMENT ON COLUMN factor_research.updated_by IS '更新人ID';
COMMENT ON COLUMN factor_research.created_at IS '创建时间';
COMMENT ON COLUMN factor_research.updated_at IS '更新时间';
COMMENT ON COLUMN factor_research.started_at IS '开始时间';
COMMENT ON COLUMN factor_research.completed_at IS '完成时间';
COMMENT ON COLUMN factor_research.estimated_completion_at IS '预计完成时间';

-- 创建黑名单表
CREATE TABLE blacklists (
    -- 主键
    id VARCHAR(36) PRIMARY KEY,

    -- 目标信息
    target_type VARCHAR(50) NOT NULL,
    target_id VARCHAR(100) NOT NULL,
    target_name VARCHAR(200),

    -- 名单信息
    list_type VARCHAR(50) NOT NULL DEFAULT 'global',
    reason TEXT NOT NULL,

    -- 管理信息
    added_by VARCHAR(36) NOT NULL,
    expire_date TIMESTAMP WITH TIME ZONE,
    is_active BOOLEAN DEFAULT TRUE NOT NULL,
    metainfo JSONB,

    -- 时间戳
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP NOT NULL,

    -- 外键约束
    CONSTRAINT fk_blacklists_added_by
        FOREIGN KEY (added_by)
        REFERENCES sys_users(id)
        ON DELETE RESTRICT,

    -- 唯一约束
    CONSTRAINT uq_blacklist_target
        UNIQUE (target_type, target_id, list_type)
);

-- 添加表注释
COMMENT ON TABLE blacklists IS '黑名单表';

-- 添加列注释
COMMENT ON COLUMN blacklists.id IS '黑名单ID';
COMMENT ON COLUMN blacklists.target_type IS '目标类型：stock/user/account';
COMMENT ON COLUMN blacklists.target_id IS '目标标识（股票代码/用户ID/账户ID）';
COMMENT ON COLUMN blacklists.target_name IS '目标名称';
COMMENT ON COLUMN blacklists.list_type IS '名单类型：global/user_specific/system';
COMMENT ON COLUMN blacklists.reason IS '加入原因';
COMMENT ON COLUMN blacklists.added_by IS '添加人ID';
COMMENT ON COLUMN blacklists.expire_date IS '过期时间';
COMMENT ON COLUMN blacklists.is_active IS '是否有效';
COMMENT ON COLUMN blacklists.metainfo IS '元数据（JSON格式）';
COMMENT ON COLUMN blacklists.created_at IS '创建时间';
COMMENT ON COLUMN blacklists.updated_at IS '更新时间';

-- 创建索引
CREATE INDEX idx_blacklists_target_type_id ON blacklists(target_type, target_id);
CREATE INDEX idx_blacklists_list_type ON blacklists(list_type);
CREATE INDEX idx_blacklists_is_active ON blacklists(is_active);
CREATE INDEX idx_blacklists_expire_date ON blacklists(expire_date);
CREATE INDEX idx_blacklists_created_at ON blacklists(created_at);
CREATE INDEX idx_blacklists_updated_at ON blacklists(updated_at);
CREATE INDEX idx_blacklists_added_by ON blacklists(added_by);

-- 创建部分索引（针对特定查询优化）
CREATE INDEX idx_blacklists_active_expired ON blacklists(is_active, expire_date)
    WHERE is_active = TRUE AND expire_date IS NOT NULL;

CREATE INDEX idx_blacklists_stock_active ON blacklists(target_type, target_id, is_active)
    WHERE target_type = 'stock' AND is_active = TRUE;

CREATE INDEX idx_blacklists_user_active ON blacklists(target_type, target_id, is_active)
    WHERE target_type = 'user' AND is_active = TRUE;

-- ============================================================
-- 第二部分：TimescaleDB时序表
-- 注意：这些表将转换为超表，支持时序数据处理
-- ============================================================

-- ------------------------------------------------------------
-- 2.1 行情数据时序表
-- ------------------------------------------------------------

-- A股日线行情表（TimescaleDB超表）
CREATE TABLE stock_daily (
    id VARCHAR(36),
    ts_code VARCHAR(12) NOT NULL,
    trade_date DATE NOT NULL,
    UNIQUE (ts_code, trade_date),
    open NUMERIC(9,3),
    high NUMERIC(9,3),
    low NUMERIC(9,3),
    close NUMERIC(9,3),
    pre_close NUMERIC(9,3),
    change NUMERIC(10,3),
    pct_chg NUMERIC(18,6),            -- 2026-09-19 对齐 dev：原 NUMERIC(10,4) 偏窄
    vol BIGINT,
    amount NUMERIC(16,4),
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

COMMENT ON TABLE stock_daily IS 'A股日线行情表（TimescaleDB超表）';
COMMENT ON COLUMN stock_daily.ts_code IS '股票TS代码（包含交易所后缀）';
COMMENT ON COLUMN stock_daily.trade_date IS '交易日期（格式：YYYYMMDD）';
COMMENT ON COLUMN stock_daily.open IS '当日开盘价（精确到厘）';
COMMENT ON COLUMN stock_daily.high IS '当日最高价（精确到厘）';
COMMENT ON COLUMN stock_daily.low IS '当日最低价（精确到厘）';
COMMENT ON COLUMN stock_daily.close IS '当日收盘价（未复权）';
COMMENT ON COLUMN stock_daily.pre_close IS '除权后的昨日收盘价（用于计算涨跌幅）';
COMMENT ON COLUMN stock_daily.change IS '涨跌额（收盘价-除权昨收价）';
COMMENT ON COLUMN stock_daily.pct_chg IS '涨跌幅百分比（计算公式：(close-pre_close)/pre_close）';
COMMENT ON COLUMN stock_daily.vol IS '成交量（单位：手，1手=100股）';
COMMENT ON COLUMN stock_daily.amount IS '成交额（单位：千元人民币）';
COMMENT ON COLUMN stock_daily.created_at IS '数据首次入库时间';
COMMENT ON COLUMN stock_daily.updated_at IS '数据最后更新时间';

-- 股票分钟行情表（TimescaleDB超表）
CREATE TABLE stock_minutes (
    id VARCHAR(36),
    ts_code VARCHAR(12) NOT NULL,
    freq VARCHAR(5) NOT NULL CHECK (freq IN ('1min','5min','15min','30min','60min')),
    trade_time TIMESTAMPTZ NOT NULL,
    open NUMERIC(9,4) NOT NULL,
    high NUMERIC(9,4) NOT NULL,
    low NUMERIC(9,4) NOT NULL,
    close NUMERIC(9,4) NOT NULL,
    vol BIGINT,
    amount NUMERIC(16,4) NOT NULL,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

COMMENT ON TABLE stock_minutes IS 'A股分钟级行情数据（TimescaleDB超表）';
COMMENT ON COLUMN stock_minutes.ts_code IS '股票TS代码（含交易所后缀）';
COMMENT ON COLUMN stock_minutes.freq IS 'K线频度（1min/5min/15min/30min/60min）';
COMMENT ON COLUMN stock_minutes.trade_time IS '精确交易时间（含日期和时分秒）';
COMMENT ON COLUMN stock_minutes.open IS '分钟周期开盘价';
COMMENT ON COLUMN stock_minutes.high IS '分钟周期最高价';
COMMENT ON COLUMN stock_minutes.low IS '分钟周期最低价';
COMMENT ON COLUMN stock_minutes.close IS '分钟周期收盘价';
COMMENT ON COLUMN stock_minutes.vol IS '成交量（单位：手，1手=100股）';
COMMENT ON COLUMN stock_minutes.amount IS '成交金额（单位：元人民币）';
COMMENT ON COLUMN stock_minutes.created_at IS '数据入库时间（自动记录）';

-- 周线行情表（TimescaleDB超表）
CREATE TABLE stock_weekly (
    id VARCHAR(36),
    ts_code VARCHAR(12) NOT NULL,
    trade_date DATE NOT NULL,
    open NUMERIC(9,4) NOT NULL,
    high NUMERIC(9,4) NOT NULL,
    low NUMERIC(9,4) NOT NULL,
    close NUMERIC(9,4) NOT NULL,
    pre_close NUMERIC(9,4) NOT NULL,
    change NUMERIC(9,4) NOT NULL,
    pct_chg NUMERIC(18,6) NOT NULL,
    vol BIGINT,
    amount NUMERIC(18,2) NOT NULL,
    week_start DATE,
    week_end DATE,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_stock_weekly_code_date ON stock_weekly(ts_code, trade_date);
CREATE INDEX IF NOT EXISTS idx_stock_weekly_id ON stock_weekly(id);


COMMENT ON TABLE stock_weekly IS 'A股周线行情数据表（TimescaleDB超表）';
COMMENT ON COLUMN stock_weekly.ts_code IS '股票TS代码（含交易所后缀）';
COMMENT ON COLUMN stock_weekly.trade_date IS '周线交易日（每周最后一个交易日）';
COMMENT ON COLUMN stock_weekly.open IS '周一开盘价';
COMMENT ON COLUMN stock_weekly.high IS '周内最高价';
COMMENT ON COLUMN stock_weekly.low IS '周内最低价';
COMMENT ON COLUMN stock_weekly.close IS '周五收盘价（未复权）';
COMMENT ON COLUMN stock_weekly.pre_close IS '上周收盘价（用于计算涨跌幅）';
COMMENT ON COLUMN stock_weekly.change IS '周涨跌额（计算公式：close - pre_close）';
COMMENT ON COLUMN stock_weekly.pct_chg IS '周涨跌幅百分比（计算公式：(close-pre_close)/pre_close）';
COMMENT ON COLUMN stock_weekly.vol IS '周成交量（单位：手，1手=100股）';
COMMENT ON COLUMN stock_weekly.amount IS '周成交额（单位：元人民币）';
COMMENT ON COLUMN stock_weekly.week_start IS '周开始日期（自动计算）';
COMMENT ON COLUMN stock_weekly.week_end IS '周结束日期（自动计算）';

-- 月线行情表（TimescaleDB超表）
CREATE TABLE stock_monthly (
    id VARCHAR(36),
    ts_code VARCHAR(12) NOT NULL,
    trade_date DATE NOT NULL,
    open NUMERIC(9,4) NOT NULL,
    high NUMERIC(9,4) NOT NULL,
    low NUMERIC(9,4) NOT NULL,
    close NUMERIC(9,4) NOT NULL,
    pre_close NUMERIC(9,4) NOT NULL,
    change NUMERIC(9,4) NOT NULL,
    pct_chg NUMERIC(18,6) NOT NULL,
    vol BIGINT,
    amount NUMERIC(16,4) NOT NULL,
    month_start DATE,
    month_end DATE,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_stock_monthly_code_date ON stock_monthly(ts_code, trade_date);
CREATE INDEX IF NOT EXISTS idx_stock_monthly_id ON stock_monthly(id);


COMMENT ON TABLE stock_monthly IS 'A股月线行情数据表（TimescaleDB超表）';
COMMENT ON COLUMN stock_monthly.ts_code IS '股票TS代码（含交易所后缀）';
COMMENT ON COLUMN stock_monthly.trade_date IS '月线交易日（每月最后一个交易日）';
COMMENT ON COLUMN stock_monthly.open IS '月初开盘价';
COMMENT ON COLUMN stock_monthly.high IS '月内最高价';
COMMENT ON COLUMN stock_monthly.low IS '月内最低价';
COMMENT ON COLUMN stock_monthly.close IS '月末收盘价（未复权）';
COMMENT ON COLUMN stock_monthly.pre_close IS '上月收盘价（用于计算涨跌幅）';
COMMENT ON COLUMN stock_monthly.change IS '月涨跌额（计算公式：close - pre_close）';
COMMENT ON COLUMN stock_monthly.pct_chg IS '月涨跌幅百分比（计算公式：(close-pre_close)/pre_close）';
COMMENT ON COLUMN stock_monthly.vol IS '月成交量（单位：手，1手=100股）';
COMMENT ON COLUMN stock_monthly.amount IS '月成交额（单位：元人民币）';
COMMENT ON COLUMN stock_monthly.month_start IS '月开始日期（自动计算）';
COMMENT ON COLUMN stock_monthly.month_end IS '月结束日期（自动计算）';

-- 复权因子表（TimescaleDB超表）
CREATE TABLE stock_adj_factor (
    id VARCHAR(36),
    ts_code VARCHAR(12) NOT NULL,
    trade_date DATE NOT NULL,
    adj_factor NUMERIC(18,10) NOT NULL,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (ts_code, trade_date)
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_stock_adj_factor_code_date ON stock_adj_factor(ts_code, trade_date);
-- ⚠️ 2026-09-19 说明：本索引**保持 UNIQUE**（与现有库 dev 一致）。
--    （曾一度改为非唯一，是因为当时把本表当作超表 —— 超表不允许「唯一索引不含分区列」。
--      但本表**不做超表**，见上方 `create_hypertable` 的移除说明，故此约束成立且应保留。）
CREATE UNIQUE INDEX IF NOT EXISTS uq_stock_adj_factor_id ON stock_adj_factor(id);


COMMENT ON TABLE stock_adj_factor IS '股票复权因子数据表（TimescaleDB超表）';
COMMENT ON COLUMN stock_adj_factor.ts_code IS '股票TS代码（含交易所后缀）';
COMMENT ON COLUMN stock_adj_factor.trade_date IS '交易日期（格式：YYYYMMDD）';
COMMENT ON COLUMN stock_adj_factor.adj_factor IS '复权因子（高精度数值，用于计算复权价格）';

-- A股复权行情表（TimescaleDB超表）
CREATE TABLE stock_adjusted_prices (
    id VARCHAR(36),
    ts_code VARCHAR(12) NOT NULL,
    trade_date DATE NOT NULL,
    asset_type CHAR(1) NOT NULL DEFAULT 'E' CHECK (asset_type IN ('E','I','C','FT','FD','O')),
    adj_type VARCHAR(3) CHECK (adj_type IN (NULL, 'qfq', 'hfq')),
    freq VARCHAR(4) NOT NULL DEFAULT 'D' CHECK (freq IN ('D','1MIN','5MIN','15MIN','30MIN','60MIN')),
    open NUMERIC(9,4) NOT NULL,
    high NUMERIC(9,4) NOT NULL,
    low NUMERIC(9,4) NOT NULL,
    close NUMERIC(9,4) NOT NULL,
    pre_close NUMERIC(9,4) NOT NULL,
    change NUMERIC(9,4) NOT NULL,
    pct_chg NUMERIC(18,6) NOT NULL,
    vol BIGINT,
    amount NUMERIC(16,4) NOT NULL,
    ma_values JSONB,
    adj_factor NUMERIC(18,10) NOT NULL,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uq_stock_adj_prices_code_date_type UNIQUE (ts_code, trade_date, adj_type)
);

COMMENT ON TABLE stock_adjusted_prices IS 'A股复权行情数据表（TimescaleDB超表）';
COMMENT ON COLUMN stock_adjusted_prices.ts_code IS '股票TS代码（含交易所后缀）';
COMMENT ON COLUMN stock_adjusted_prices.trade_date IS '交易日期';
COMMENT ON COLUMN stock_adjusted_prices.asset_type IS '资产类型：E-股票，I-指数，C-可转债，FT-期货，FD-基金，O-其他';
COMMENT ON COLUMN stock_adjusted_prices.adj_type IS '复权类型：qfq-前复权，hfq-后复权';
COMMENT ON COLUMN stock_adjusted_prices.freq IS '数据频率';
COMMENT ON COLUMN stock_adjusted_prices.ma_values IS '移动平均线值（JSON格式）';
COMMENT ON COLUMN stock_adjusted_prices.adj_factor IS '复权因子';

-- 每日指标表（TimescaleDB超表）
CREATE TABLE stock_daily_basic (
    id VARCHAR(36),
    ts_code VARCHAR(12) NOT NULL,
    trade_date DATE NOT NULL,
    UNIQUE (ts_code, trade_date),
    close NUMERIC(9,4) NOT NULL,
    turnover_rate NUMERIC(18,6),
    turnover_rate_f NUMERIC(18,6),
    volume_ratio NUMERIC(18,6),
    pe NUMERIC(18,6),
    pe_ttm NUMERIC(18,6),
    pb NUMERIC(18,6),
    ps NUMERIC(18,6),
    ps_ttm NUMERIC(18,6),
    dv_ratio NUMERIC(18,6),
    dv_ttm NUMERIC(18,6),
    total_share NUMERIC(16,4),
    float_share NUMERIC(16,4),
    free_share NUMERIC(16,4),
    total_mv NUMERIC(18,4),
    circ_mv NUMERIC(18,4),
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_stock_daily_basic_code_date ON stock_daily_basic(ts_code, trade_date);
CREATE INDEX IF NOT EXISTS idx_stock_daily_basic_id ON stock_daily_basic(id);
CREATE INDEX IF NOT EXISTS idx_stock_daily_basic_date ON stock_daily_basic(trade_date DESC);


COMMENT ON TABLE stock_daily_basic IS '股票每日基本面指标数据表（TimescaleDB超表）';
COMMENT ON COLUMN stock_daily_basic.ts_code IS '股票TS代码（含交易所后缀）';
COMMENT ON COLUMN stock_daily_basic.trade_date IS '交易日期';
COMMENT ON COLUMN stock_daily_basic.close IS '收盘价';
COMMENT ON COLUMN stock_daily_basic.turnover_rate IS '换手率（%）';
COMMENT ON COLUMN stock_daily_basic.turnover_rate_f IS '换手率（自由流通股）';
COMMENT ON COLUMN stock_daily_basic.volume_ratio IS '量比';
COMMENT ON COLUMN stock_daily_basic.pe IS '市盈率（总市值/净利润）';
COMMENT ON COLUMN stock_daily_basic.pe_ttm IS '市盈率（TTM）';
COMMENT ON COLUMN stock_daily_basic.pb IS '市净率（总市值/净资产）';
COMMENT ON COLUMN stock_daily_basic.ps IS '市销率';
COMMENT ON COLUMN stock_daily_basic.ps_ttm IS '市销率（TTM）';
COMMENT ON COLUMN stock_daily_basic.dv_ratio IS '股息率（%）';
COMMENT ON COLUMN stock_daily_basic.dv_ttm IS '股息率（TTM）';
COMMENT ON COLUMN stock_daily_basic.total_share IS '总股本（万股）';
COMMENT ON COLUMN stock_daily_basic.float_share IS '流通股本（万股）';
COMMENT ON COLUMN stock_daily_basic.free_share IS '自由流通股本（万股）';
COMMENT ON COLUMN stock_daily_basic.total_mv IS '总市值（万元）';
COMMENT ON COLUMN stock_daily_basic.circ_mv IS '流通市值（万元）';

-- 每日涨跌停价格表（TimescaleDB超表）
CREATE TABLE stock_daily_limit (
    id VARCHAR(36),
    ts_code VARCHAR(12) NOT NULL,
    trade_date DATE NOT NULL,
    pre_close NUMERIC(9,4),
    up_limit NUMERIC(9,4) NOT NULL,
    down_limit NUMERIC(9,4) NOT NULL,
    up_percent NUMERIC(5,2),
    down_percent NUMERIC(5,2),
    price_range NUMERIC(9,4),
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (ts_code, trade_date)
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_stock_daily_limit_code_date ON stock_daily_limit(ts_code, trade_date);
CREATE INDEX IF NOT EXISTS idx_stock_daily_limit_id ON stock_daily_limit(id);
CREATE INDEX IF NOT EXISTS idx_stock_daily_limit_date ON stock_daily_limit(trade_date DESC);

COMMENT ON TABLE stock_daily_limit IS '股票每日涨跌停价格表（TimescaleDB超表）';
COMMENT ON COLUMN stock_daily_limit.ts_code IS '股票TS代码（含交易所后缀）';
COMMENT ON COLUMN stock_daily_limit.trade_date IS '交易日期';
COMMENT ON COLUMN stock_daily_limit.pre_close IS '前收盘价';
COMMENT ON COLUMN stock_daily_limit.up_limit IS '涨停价';
COMMENT ON COLUMN stock_daily_limit.down_limit IS '跌停价';
COMMENT ON COLUMN stock_daily_limit.up_percent IS '涨停幅度（%）';
COMMENT ON COLUMN stock_daily_limit.down_percent IS '跌停幅度（%）';
COMMENT ON COLUMN stock_daily_limit.price_range IS '价格区间（涨停价-跌停价）';

-- 涨跌停板每日统计表（Tushare limit_list_d；TimescaleDB 超表）
-- 用途：行业热度 / 连板 / 封板结构；数据起点约 2020-01（Tushare 接口限制）
CREATE TABLE stock_limit_list (
    trade_date DATE NOT NULL,
    ts_code VARCHAR(12) NOT NULL,
    industry VARCHAR(100),
    name VARCHAR(100),
    close NUMERIC(12,4),
    pct_chg NUMERIC(10,4),
    amount NUMERIC(20,4),
    limit_amount NUMERIC(20,4),
    float_mv NUMERIC(20,4),
    total_mv NUMERIC(20,4),
    turnover_ratio NUMERIC(10,4),
    fd_amount NUMERIC(20,4),
    first_time VARCHAR(10),
    last_time VARCHAR(10),
    open_times INT,
    up_stat VARCHAR(50),
    limit_times INT,
    limit_type VARCHAR(2),
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (ts_code, trade_date)
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_stock_limit_list_code_date ON stock_limit_list(ts_code, trade_date);
CREATE INDEX IF NOT EXISTS idx_stock_limit_list_date ON stock_limit_list(trade_date DESC);
CREATE INDEX IF NOT EXISTS idx_stock_limit_list_code ON stock_limit_list(ts_code);

COMMENT ON TABLE stock_limit_list IS '涨跌停板每日统计表（Tushare limit_list_d，2020-01 起；TimescaleDB超表）';
COMMENT ON COLUMN stock_limit_list.trade_date IS '交易日期';
COMMENT ON COLUMN stock_limit_list.ts_code IS '股票TS代码（含交易所后缀）';
COMMENT ON COLUMN stock_limit_list.industry IS 'Tushare 行业（非申万；申万映射需 index_member_all PIT）';
COMMENT ON COLUMN stock_limit_list.limit_type IS 'U=涨停 D=跌停 Z=炸板';
COMMENT ON COLUMN stock_limit_list.limit_times IS '连板数（U 行有效；Z/D 可能为空）';
COMMENT ON COLUMN stock_limit_list.fd_amount IS '封单金额（Tushare 原字段；⚠️与 float_mv 比率中位数约 8x，单位待核，暂不作封单/流通特征）';
COMMENT ON COLUMN stock_limit_list.limit_amount IS '板上成交额（Tushare 原字段；当前样本多为空）';
COMMENT ON COLUMN stock_limit_list.amount IS '成交额（元）';
COMMENT ON COLUMN stock_limit_list.float_mv IS '流通市值（元）';
COMMENT ON COLUMN stock_limit_list.total_mv IS '总市值（元）';
COMMENT ON COLUMN stock_limit_list.turnover_ratio IS '换手率（%）';
COMMENT ON COLUMN stock_limit_list.first_time IS '首次封板时间 HHMMSS';
COMMENT ON COLUMN stock_limit_list.last_time IS '最后封板时间 HHMMSS';
COMMENT ON COLUMN stock_limit_list.open_times IS '开板次数';
COMMENT ON COLUMN stock_limit_list.up_stat IS '涨停统计（Tushare 原字段）';

-- 个股资金流向表（TimescaleDB超表）
CREATE TABLE stock_moneyflow (
    -- ⚠️ 2026-09-19 修复：原为 `id VARCHAR(36) PRIMARY KEY` —— 主键落在 `id` 单列上、
    --    **不含分区列 `trade_date`**，导致 `create_hypertable` 直接失败：
    --      cannot create a unique index without the column "trade_date" (used in partitioning)
    --    业务键已是下方 `UNIQUE (ts_code, trade_date)`（与现有库一致，dev 亦无 PK）→ 去掉 PK。
    id VARCHAR(36),
    ts_code VARCHAR(12) NOT NULL,
    trade_date DATE NOT NULL,
    buy_sm_vol INT,
    buy_sm_amount NUMERIC(18,6),
    sell_sm_vol INT,
    sell_sm_amount NUMERIC(18,6),
    buy_md_vol INT,
    buy_md_amount NUMERIC(18,6),
    sell_md_vol INT,
    sell_md_amount NUMERIC(18,6),
    buy_lg_vol INT,
    buy_lg_amount NUMERIC(18,6),
    sell_lg_vol INT,
    sell_lg_amount NUMERIC(18,6),
    buy_elg_vol INT,
    buy_elg_amount NUMERIC(18,6),
    sell_elg_vol INT,
    sell_elg_amount NUMERIC(18,6),
    net_mf_vol INT,
    net_mf_amount NUMERIC(18,6),
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (ts_code, trade_date)
);

COMMENT ON TABLE stock_moneyflow IS '个股资金流向数据表（TimescaleDB超表）';
COMMENT ON COLUMN stock_moneyflow.ts_code IS '股票TS代码（含交易所后缀）';
COMMENT ON COLUMN stock_moneyflow.trade_date IS '交易日期';
COMMENT ON COLUMN stock_moneyflow.buy_sm_vol IS '小单买入量（手）';
COMMENT ON COLUMN stock_moneyflow.buy_sm_amount IS '小单买入金额（万元）';
COMMENT ON COLUMN stock_moneyflow.sell_sm_vol IS '小单卖出量（手）';
COMMENT ON COLUMN stock_moneyflow.sell_sm_amount IS '小单卖出金额（万元）';
COMMENT ON COLUMN stock_moneyflow.buy_md_vol IS '中单买入量（手）';
COMMENT ON COLUMN stock_moneyflow.buy_md_amount IS '中单买入金额（万元）';
COMMENT ON COLUMN stock_moneyflow.sell_md_vol IS '中单卖出量（手）';
COMMENT ON COLUMN stock_moneyflow.sell_md_amount IS '中单卖出金额（万元）';
COMMENT ON COLUMN stock_moneyflow.buy_lg_vol IS '大单买入量（手）';
COMMENT ON COLUMN stock_moneyflow.buy_lg_amount IS '大单买入金额（万元）';
COMMENT ON COLUMN stock_moneyflow.sell_lg_vol IS '大单卖出量（手）';
COMMENT ON COLUMN stock_moneyflow.sell_lg_amount IS '大单卖出金额（万元）';
COMMENT ON COLUMN stock_moneyflow.buy_elg_vol IS '特大单买入量（手）';
COMMENT ON COLUMN stock_moneyflow.buy_elg_amount IS '特大单买入金额（万元）';
COMMENT ON COLUMN stock_moneyflow.sell_elg_vol IS '特大单卖出量（手）';
COMMENT ON COLUMN stock_moneyflow.sell_elg_amount IS '特大单卖出金额（万元）';
COMMENT ON COLUMN stock_moneyflow.net_mf_vol IS '净流入量（手）';
COMMENT ON COLUMN stock_moneyflow.net_mf_amount IS '净流入金额（万元）';

-- ------------------------------------------------------------
-- 2.2 ETF行情时序表
-- ------------------------------------------------------------

    -- ETF日线行情表（TimescaleDB超表）
    CREATE TABLE etf_daily (
    ts_code VARCHAR(20) NOT NULL,
    trade_date DATE NOT NULL,
    open NUMERIC(10,4) NOT NULL,
    high NUMERIC(10,4) NOT NULL,
    low NUMERIC(10,4) NOT NULL,
    close NUMERIC(10,4) NOT NULL,
    pre_close NUMERIC(10,4) NOT NULL,
    change NUMERIC(10,4) NOT NULL,
    pct_chg NUMERIC(18,6) NOT NULL,
    vol BIGINT,
    amount NUMERIC(16,4) NOT NULL,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (ts_code, trade_date)
);

COMMENT ON TABLE etf_daily IS 'ETF日线行情数据（TimescaleDB超表）';
COMMENT ON COLUMN etf_daily.ts_code IS 'ETF代码';
COMMENT ON COLUMN etf_daily.trade_date IS '交易日期';
COMMENT ON COLUMN etf_daily.open IS '开盘价';
COMMENT ON COLUMN etf_daily.high IS '最高价';
COMMENT ON COLUMN etf_daily.low IS '最低价';
COMMENT ON COLUMN etf_daily.close IS '收盘价';
COMMENT ON COLUMN etf_daily.pre_close IS '前收盘价';
COMMENT ON COLUMN etf_daily.change IS '涨跌额';
COMMENT ON COLUMN etf_daily.pct_chg IS '涨跌幅（%）';
COMMENT ON COLUMN etf_daily.vol IS '成交量（手）';
COMMENT ON COLUMN etf_daily.amount IS '成交额（单位：千元人民币）';

-- ETF历史分钟行情数据（TimescaleDB超表）
CREATE TABLE etf_minute (
    id VARCHAR(36),
    ts_code VARCHAR(20) NOT NULL REFERENCES etf_basic(ts_code),
    freq VARCHAR(10) NOT NULL,
    trade_time TIMESTAMPTZ NOT NULL,
    open NUMERIC(10,4) NOT NULL,
    close NUMERIC(10,4) NOT NULL,
    high NUMERIC(10,4) NOT NULL,
    low NUMERIC(10,4) NOT NULL,
    vol BIGINT,
    amount NUMERIC(16,4) NOT NULL,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (ts_code, freq, trade_time)
);

COMMENT ON TABLE etf_minute IS 'ETF历史分钟行情数据（TimescaleDB超表）';
COMMENT ON COLUMN etf_minute.ts_code IS 'ETF代码';
COMMENT ON COLUMN etf_minute.freq IS '频率：1min/5min/15min/30min/60min';
COMMENT ON COLUMN etf_minute.trade_time IS '交易时间';
COMMENT ON COLUMN etf_minute.open IS '开盘价';
COMMENT ON COLUMN etf_minute.close IS '收盘价';
COMMENT ON COLUMN etf_minute.high IS '最高价';
COMMENT ON COLUMN etf_minute.low IS '最低价';
COMMENT ON COLUMN etf_minute.vol IS '成交量（手）';
COMMENT ON COLUMN etf_minute.amount IS '成交额（万元）';

-- ETF复权因子（TimescaleDB超表）
CREATE TABLE fund_adj_factor (
    ts_code VARCHAR(20) NOT NULL REFERENCES etf_basic(ts_code),
    trade_date DATE NOT NULL,
    adj_factor NUMERIC(16,8) NOT NULL,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (ts_code, trade_date)
);

COMMENT ON TABLE fund_adj_factor IS '基金复权因子数据（TimescaleDB超表）';
COMMENT ON COLUMN fund_adj_factor.ts_code IS 'ETF代码';
COMMENT ON COLUMN fund_adj_factor.trade_date IS '交易日期';
COMMENT ON COLUMN fund_adj_factor.adj_factor IS '复权因子';

-- ------------------------------------------------------------
-- 2.3 指数行情时序表
-- ------------------------------------------------------------

-- 指数日线行情数据（TimescaleDB超表）
CREATE TABLE index_daily (
    ts_code VARCHAR(20) NOT NULL,
    trade_date DATE NOT NULL,
    close NUMERIC(18,6) NOT NULL,
    open NUMERIC(18,6),
    high NUMERIC(18,6),
    low NUMERIC(18,6),
    pre_close NUMERIC(18,6),
    change NUMERIC(18,6),
    pct_chg NUMERIC(10,6),
    vol BIGINT,
    amount NUMERIC(18,4),
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (ts_code, trade_date)
);

COMMENT ON TABLE index_daily IS '指数日线行情数据（TimescaleDB超表）';
COMMENT ON COLUMN index_daily.ts_code IS '指数代码';
COMMENT ON COLUMN index_daily.trade_date IS '交易日期';
COMMENT ON COLUMN index_daily.close IS '收盘价';
COMMENT ON COLUMN index_daily.open IS '开盘价';
COMMENT ON COLUMN index_daily.high IS '最高价';
COMMENT ON COLUMN index_daily.low IS '最低价';
COMMENT ON COLUMN index_daily.pre_close IS '前收盘价';
COMMENT ON COLUMN index_daily.change IS '涨跌额';
COMMENT ON COLUMN index_daily.pct_chg IS '涨跌幅（%）';
COMMENT ON COLUMN index_daily.vol IS '成交量（手）';
COMMENT ON COLUMN index_daily.amount IS '成交额（单位：千元人民币）';

-- 指数成分股权重表
-- 存储各指数在特定日期的成分股及其权重，支持历史时点查询
-- 数据来源：Tushare index_weight 接口 / Baostock hs300/zz500 成分股接口
CREATE TABLE index_weight (
    id VARCHAR(36),
    index_code VARCHAR(20) NOT NULL,
    ts_code VARCHAR(20) NOT NULL,
    weight NUMERIC(12, 8),
    trade_date DATE NOT NULL,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    -- 同一指数同一股票在同一天只有一条记录
    PRIMARY KEY (index_code, ts_code, trade_date)
);

COMMENT ON TABLE index_weight IS '指数成分股权重表';
COMMENT ON COLUMN index_weight.index_code IS '指数代码，关联 index_basic.ts_code';
COMMENT ON COLUMN index_weight.ts_code IS '股票代码，关联 stock_basic.ts_code';
COMMENT ON COLUMN index_weight.weight IS '成分股权重（小数形式，如 0.0352 表示 3.52%）';
COMMENT ON COLUMN index_weight.trade_date IS '权重生效日期';

CREATE INDEX idx_index_weight_code ON index_weight(index_code, trade_date);
CREATE INDEX idx_index_weight_stock ON index_weight(ts_code);

-- ------------------------------------------------------------
-- 2.4 绩效和信号时序表
-- ------------------------------------------------------------

-- 账户每日绩效表（TimescaleDB超表）
CREATE TABLE account_daily_performance (
    id VARCHAR(36),
    account_id VARCHAR(36) NOT NULL REFERENCES accounts(id),
    user_id VARCHAR(36) NOT NULL REFERENCES sys_users(id),
    trade_date DATE NOT NULL,
    total_asset NUMERIC(16,4) NOT NULL,
    cash NUMERIC(16,4) NOT NULL,
    market_value NUMERIC(16,4) NOT NULL,
    daily_pnl NUMERIC(16,4) NOT NULL,
    daily_return NUMERIC(10,6) NOT NULL,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

COMMENT ON TABLE account_daily_performance IS '账户每日绩效快照表（TimescaleDB超表）';
COMMENT ON COLUMN account_daily_performance.account_id IS '账户ID';
COMMENT ON COLUMN account_daily_performance.user_id IS '用户ID';
COMMENT ON COLUMN account_daily_performance.trade_date IS '交易日期';
COMMENT ON COLUMN account_daily_performance.total_asset IS '总资产';
COMMENT ON COLUMN account_daily_performance.cash IS '现金';
COMMENT ON COLUMN account_daily_performance.market_value IS '持仓市值';
COMMENT ON COLUMN account_daily_performance.daily_pnl IS '当日盈亏';
COMMENT ON COLUMN account_daily_performance.daily_return IS '当日收益率（%）';

-- 策略每日绩效表（TimescaleDB超表）
CREATE TABLE strategy_daily_performance (
    id VARCHAR(36),
    strategy_id VARCHAR(36) REFERENCES strategies(id),
    trade_date DATE NOT NULL,
    daily_return NUMERIC(10,6),                              -- v3.3: 改为可选（初始日无前值时为 0）
    total_return NUMERIC(10,6),                              -- v3.3: 改为可选
    max_drawdown NUMERIC(10,6),                              -- v3.3: 改为可选
    sharpe_ratio NUMERIC(10,6),
    annual_volatility NUMERIC(10,6),                          -- 2026-09-19 新增：年化波动率（= 日频 std × √252）
    benchmark_annual_vol NUMERIC(10,6),                       -- 2026-09-19 新增：同窗口基准（CSI500）年化波动率（L2 归因用）
    total_assets NUMERIC(16,4),                              -- v3.3: 当日总资产（策略真实净值）
    cash NUMERIC(18,2),                                      -- 策略现金台账（虚拟子账户）
    peak_nav NUMERIC(18,2),                                  -- 运行峰值净值（用于回撤计算）
    strategy_run_id VARCHAR(36),                             -- v3.3: 关联 strategy_runs.id
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

COMMENT ON TABLE strategy_daily_performance IS '策略每日绩效指标表（TimescaleDB超表）';
COMMENT ON COLUMN strategy_daily_performance.strategy_id IS '策略ID';
COMMENT ON COLUMN strategy_daily_performance.trade_date IS '交易日期';
COMMENT ON COLUMN strategy_daily_performance.daily_return IS '当日收益率（%）';
COMMENT ON COLUMN strategy_daily_performance.total_return IS '累计收益率（%）';
COMMENT ON COLUMN strategy_daily_performance.max_drawdown IS '最大回撤（%）';
COMMENT ON COLUMN strategy_daily_performance.sharpe_ratio IS '夏普比率';
COMMENT ON COLUMN strategy_daily_performance.annual_volatility IS '年化波动率（= 日收益率标准差 × √252）；用于准入 B5 判据与实盘波动放大告警。⚠️ 与回测结果里的 `volatility`（日频）区分，差 √252 倍';
COMMENT ON COLUMN strategy_daily_performance.benchmark_annual_vol IS '同窗口基准（CSI500 000905.SH）年化波动率；用于「策略变野 vs 市场变野」归因（L2）—— 仅当策略波动相对基准也放大，才判为策略问题';
COMMENT ON COLUMN strategy_daily_performance.total_assets IS '当日总资产（策略真实净值）';
COMMENT ON COLUMN strategy_daily_performance.cash IS '策略现金台账（虚拟子账户）';
COMMENT ON COLUMN strategy_daily_performance.peak_nav IS '运行峰值净值（用于回撤计算）';

-- 信号记录表（TimescaleDB超表）
CREATE TABLE signals (
    id VARCHAR(36),
    strategy_id VARCHAR(36) REFERENCES strategies(id),  -- v3.3: 改为可选
    ts_code VARCHAR(12) NOT NULL,
    direction VARCHAR(10) DEFAULT 'buy',
    signal_type VARCHAR(10) NOT NULL CHECK (signal_type IN ('buy', 'sell', 'hold')),
    signal_time TIMESTAMPTZ NOT NULL,
    price NUMERIC(10,4),
    quantity INT DEFAULT 0,
    price_limit_low DOUBLE PRECISION,   -- 2026-09-19 对齐 dev：原 NUMERIC(10,4)
    price_limit_high DOUBLE PRECISION,  -- 2026-09-19 对齐 dev
    max_slippage_pct DOUBLE PRECISION DEFAULT 0.02,  -- 2026-09-19 对齐 dev
    order_type VARCHAR(20) DEFAULT 'limit_range' CHECK (order_type IN ('limit', 'limit_range', 'market')),
    strength NUMERIC(5,2),
    confidence NUMERIC(5,4) DEFAULT 1.0,
    reason TEXT,
    -- ⚠️ 2026-09-19 订正：原 CHECK 只有 8 个值，**缺 `pending_confirm` / `promoted`**，
    --    而现有库（dev）实际使用 `pending_confirm`（ETF 底部候选待确认）→
    --    按本脚本重建后**数据装载会被 CHECK 拦下**。现对齐 dev 的 10 个值。
    signal_status VARCHAR(20) DEFAULT 'pending_manual' CHECK (signal_status IN ('pending_manual', 'confirmed', 'executed', 'partial', 'cancelled', 'rejected', 'expired', 'approved', 'pending_confirm', 'promoted')),  -- v3.3: 统一信号状态字段（v3.x 补 pending_confirm/promoted）
    order_id VARCHAR(36),
    reviewed_at TIMESTAMPTZ,
    reviewed_by VARCHAR(36),
    account_id VARCHAR(36) REFERENCES accounts(id),
    strategy_version_id VARCHAR(36) CONSTRAINT fk_signals_version REFERENCES strategy_versions(id) ON DELETE SET NULL,  -- v3.3: FK（生成该信号的策略版本ID）；约束名对齐 dev
    parent_id VARCHAR(36),  -- v3.4: 父信号ID（候选→买入信号 链路关联）。FK REFERENCES signals(id) 受 TimescaleDB 超表约束（signals.id 无单列唯一索引），实库以 ALTER TABLE 添加
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

COMMENT ON TABLE signals IS '策略交易信号记录表（TimescaleDB超表）';
COMMENT ON COLUMN signals.strategy_id IS '策略ID';
COMMENT ON COLUMN signals.account_id IS '关联的交易账户ID';
COMMENT ON COLUMN signals.strategy_version_id IS 'v3.1: 生成该信号的策略版本ID，用于溯源';
COMMENT ON COLUMN signals.parent_id IS 'v3.4: 父信号ID。候选(promoted)→买入信号(pending_manual)链路关联，用于全链路追溯';
COMMENT ON COLUMN signals.ts_code IS '股票代码';
COMMENT ON COLUMN signals.direction IS '交易方向：buy-买入, sell-卖出';
COMMENT ON COLUMN signals.signal_type IS '信号类型：buy-买入, sell-卖出, hold-持有';
COMMENT ON COLUMN signals.signal_time IS '信号时间';
COMMENT ON COLUMN signals.price IS '参考价格（触发时的收盘价）';
COMMENT ON COLUMN signals.quantity IS '建议数量（股）';
COMMENT ON COLUMN signals.price_limit_low IS '可接受最低成交价';
COMMENT ON COLUMN signals.price_limit_high IS '可接受最高成交价';
COMMENT ON COLUMN signals.max_slippage_pct IS '最大可接受滑点（默认2%）';
COMMENT ON COLUMN signals.order_type IS '订单类型：limit-限价, limit_range-限价区间, market-市价';
COMMENT ON COLUMN signals.strength IS '信号强度（0-100）';
COMMENT ON COLUMN signals.confidence IS '置信度（0-1）';
COMMENT ON COLUMN signals.reason IS '信号产生原因';
COMMENT ON COLUMN signals.signal_status IS '信号状态: pending_manual-待人工确认, confirmed-已确认成交, executed-已执行, partial-部分成交, cancelled-已取消, rejected-已拒绝, expired-已过期, approved-已批准';
COMMENT ON COLUMN signals.order_id IS '关联订单ID（信号执行后回写）';
COMMENT ON COLUMN signals.reviewed_at IS '审核时间';
COMMENT ON COLUMN signals.reviewed_by IS '审核人ID';

-- 回测净值曲线表（TimescaleDB超表）
CREATE TABLE backtest_equity_curves (
    id VARCHAR(36),
    task_id VARCHAR(36) NOT NULL REFERENCES backtest_tasks(id) ON DELETE CASCADE,  -- v3.3 ON DELETE CASCADE  -- v3.3: cascade
    trade_date DATE NOT NULL,
    equity NUMERIC(16,4) NOT NULL,
    cash NUMERIC(16,4) NOT NULL,
    market_value NUMERIC(16,4) NOT NULL,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

COMMENT ON TABLE backtest_equity_curves IS '回测净值曲线表（TimescaleDB超表）';
COMMENT ON COLUMN backtest_equity_curves.task_id IS '回测任务ID';
COMMENT ON COLUMN backtest_equity_curves.trade_date IS '交易日期';
COMMENT ON COLUMN backtest_equity_curves.equity IS '总权益';
COMMENT ON COLUMN backtest_equity_curves.cash IS '现金';
COMMENT ON COLUMN backtest_equity_curves.market_value IS '持仓市值';

-- 风控事件日志表（TimescaleDB超表）
CREATE TABLE risk_events (
    id VARCHAR(36),
    rule_id VARCHAR(36) NOT NULL REFERENCES risk_rules(id),
    strategy_id VARCHAR(36) REFERENCES strategies(id),
    user_id VARCHAR(36) NOT NULL REFERENCES sys_users(id),
    event_type VARCHAR(50) NOT NULL,
    event_message TEXT NOT NULL,
    trigger_value JSONB NOT NULL,
    action_taken VARCHAR(50),
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

COMMENT ON TABLE risk_events IS '风控事件触发日志表（TimescaleDB超表）';
COMMENT ON COLUMN risk_events.rule_id IS '风控规则ID';
COMMENT ON COLUMN risk_events.strategy_id IS '策略ID';
COMMENT ON COLUMN risk_events.user_id IS '用户ID';
COMMENT ON COLUMN risk_events.event_type IS '事件类型';
COMMENT ON COLUMN risk_events.event_message IS '事件描述';
COMMENT ON COLUMN risk_events.trigger_value IS '触发值（JSON格式）';
COMMENT ON COLUMN risk_events.action_taken IS '采取的行动';

-- ------------------------------------------------------------
-- 2.5 因子数据时序表
-- ------------------------------------------------------------

-- 因子数据表（TimescaleDB超表）
CREATE TABLE factor_data (
    id VARCHAR(36),
    factor_code VARCHAR(50) NOT NULL,
    ts_code VARCHAR(12) NOT NULL,
    trade_date DATE NOT NULL,
    factor_value NUMERIC(18,6),
    z_score NUMERIC(10,6),
    percentile NUMERIC(18,6),
    rank INT,
    universe_rank INT,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uq_factor_data_code_name_date UNIQUE (ts_code, factor_code, trade_date)
);

COMMENT ON TABLE factor_data IS '因子数据表（TimescaleDB超表）';
COMMENT ON COLUMN factor_data.factor_code IS '因子代码';
COMMENT ON COLUMN factor_data.ts_code IS '股票代码';
COMMENT ON COLUMN factor_data.trade_date IS '交易日';
COMMENT ON COLUMN factor_data.factor_value IS '因子原始值';
COMMENT ON COLUMN factor_data.z_score IS '标准化Z分数';
COMMENT ON COLUMN factor_data.percentile IS '百分位排名';
COMMENT ON COLUMN factor_data.rank IS '排名';
COMMENT ON COLUMN factor_data.universe_rank IS '在全市场中的排名';

-- ------------------------------------------------------------
-- 2.6 系统时序表
-- ------------------------------------------------------------

-- 交易日历史表（TimescaleDB超表）
CREATE TABLE trade_calendar (
    exchange VARCHAR(10) NOT NULL,
    cal_date DATE NOT NULL,
    is_open BOOLEAN NOT NULL DEFAULT FALSE,
    pretrade_date DATE,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (exchange, cal_date)
);

COMMENT ON TABLE trade_calendar IS '交易所交易日历表（TimescaleDB超表）';
COMMENT ON COLUMN trade_calendar.exchange IS '交易所代码：SSE-上交所, SZSE-深交所, BSE-北交所';
COMMENT ON COLUMN trade_calendar.cal_date IS '日历日期';
COMMENT ON COLUMN trade_calendar.is_open IS '是否交易日';
COMMENT ON COLUMN trade_calendar.pretrade_date IS '前一交易日';

-- 每日市场状态标签表（v3.1 新增，TimescaleDB超表）
CREATE TABLE market_state_daily (
    trade_date      DATE NOT NULL,
    regime          VARCHAR(20) NOT NULL,
    trend_strength  NUMERIC(6,4),
    momentum_score  NUMERIC(6,4),
    breadth_ratio   NUMERIC(6,4),
    volume_ratio    NUMERIC(6,4),
    volatility_pct  NUMERIC(8,4),
    above_ma20_pct  NUMERIC(6,3),
    above_ma60_pct  NUMERIC(6,3),
    limit_up_count  INT,
    avg_turnover    NUMERIC(8,4),
    classified_by   VARCHAR(50) NOT NULL DEFAULT 'unknown',
    extra           JSONB DEFAULT '{}'::JSONB,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (trade_date, classified_by)
);

COMMENT ON TABLE market_state_daily IS '每日市场状态分类标签（v3.1），用于策略选择与绩效归因';
COMMENT ON COLUMN market_state_daily.trade_date IS '交易日';
COMMENT ON COLUMN market_state_daily.regime IS '市场状态分类：BULL / NEUTRAL / BEAR';
COMMENT ON COLUMN market_state_daily.trend_strength IS '趋势强度（0~1）';
COMMENT ON COLUMN market_state_daily.momentum_score IS '动量得分（0~1）';
COMMENT ON COLUMN market_state_daily.breadth_ratio IS '市场宽度（上涨家数/总家数）';
COMMENT ON COLUMN market_state_daily.volume_ratio IS '成交量比值（当日量/20日均量）';
COMMENT ON COLUMN market_state_daily.volatility_pct IS '波动率百分比';
COMMENT ON COLUMN market_state_daily.above_ma20_pct IS '全市场站上MA20比例(%)，日终预计算（方案A）';
COMMENT ON COLUMN market_state_daily.above_ma60_pct IS '全市场站上MA60比例(%)，日终预计算（方案A）';
COMMENT ON COLUMN market_state_daily.limit_up_count IS '每日涨停家数（收盘价≥涨停价），日终预计算（方案B）';
COMMENT ON COLUMN market_state_daily.avg_turnover IS '每日全市场平均换手率(%)，日终预计算（方案B）';
COMMENT ON COLUMN market_state_daily.classified_by IS '分类器标识（策略名或版本）';
COMMENT ON COLUMN market_state_daily.extra IS '扩展字段：各策略特有的判定细节（JSONB）';

-- ============================================================
-- 第三部分：TimescaleDB超表转换
-- ============================================================

-- ⚠️ 2026-09-19 移除：`stock_daily` **不做超表**（对齐现有库 dev）。
--    原因：本表有 `uq_stock_daily_id`（`id` 单列 **UNIQUE**），而 TimescaleDB 要求
--    超表的唯一索引必须含分区列 `trade_date` → 做成超表会与既有唯一索引冲突、
--    并改变这张**策略核心大表**（690 万行）的存储/压缩特性。
--    dev 中 `stock_daily` 为**普通表**，生产库应与之一致。
--    原语句：
--      SELECT create_hypertable('stock_daily', 'trade_date',
--          chunk_time_interval => INTERVAL '7 days', if_not_exists => TRUE);

-- ⚠️ 2026-09-19 移除：`stock_daily` 的空间分区键（`add_dimension` 只对超表有效，
--    而本表已改为普通表，见上方说明）。
--    原语句：
--      SELECT add_dimension('stock_daily', 'ts_code',
--          number_partitions => 50, if_not_exists => TRUE);

-- 分钟数据分区更细（1天）
SELECT create_hypertable(
    'stock_minutes',
    'trade_time',
    chunk_time_interval => INTERVAL '1 day',
    if_not_exists => TRUE
);


-- 唯一约束：防止重复同步产生重复分钟数据（修复 2026-08 A11）
-- 注意：已存在重复数据的库需先去重再建索引：
--   DELETE FROM stock_minutes WHERE id NOT IN (SELECT MIN(id) FROM stock_minutes GROUP BY ts_code, freq, trade_time);
CREATE UNIQUE INDEX IF NOT EXISTS uq_stock_minutes_ts_freq_time ON stock_minutes (ts_code, freq, trade_time);

-- 按股票代码和频率分区
SELECT add_dimension(
    'stock_minutes',
    'ts_code',
    number_partitions => 100,
    if_not_exists => TRUE
);

SELECT add_dimension(
    'stock_minutes',
    'freq',
    number_partitions => 5,
    if_not_exists => TRUE
);

-- 周线数据转换为超表
SELECT create_hypertable(
    'stock_weekly',
    'trade_date',
    chunk_time_interval => INTERVAL '30 days',
    if_not_exists => TRUE
);

-- 月线数据转换为超表
SELECT create_hypertable(
    'stock_monthly',
    'trade_date',
    chunk_time_interval => INTERVAL '90 days',
    if_not_exists => TRUE
);

-- ⚠️ 2026-09-19 移除：`stock_adj_factor` **不做超表**（对齐现有库 dev）。
--    原因同 `stock_daily`：本表有 `uq_stock_adj_factor_id`（`id` 单列 UNIQUE），
--    与超表「唯一索引须含分区列」冲突；dev 中本表为普通表。
--    原语句：
--      SELECT create_hypertable('stock_adj_factor', 'trade_date',
--          chunk_time_interval => INTERVAL '180 days', if_not_exists => TRUE);

-- 复权行情转换为超表
SELECT create_hypertable(
    'stock_adjusted_prices',
    'trade_date',
    chunk_time_interval => INTERVAL '7 days',
    if_not_exists => TRUE
);

-- 每日指标转换为超表
SELECT create_hypertable(
    'stock_daily_basic',
    'trade_date',
    chunk_time_interval => INTERVAL '30 days',
    if_not_exists => TRUE
);

-- 涨跌停价格转换为超表
SELECT create_hypertable(
    'stock_daily_limit',
    'trade_date',
    chunk_time_interval => INTERVAL '30 days',
    if_not_exists => TRUE
);

-- 涨跌停板每日统计转换为超表
SELECT create_hypertable(
    'stock_limit_list',
    'trade_date',
    chunk_time_interval => INTERVAL '30 days',
    if_not_exists => TRUE
);

-- 资金流向转换为超表
SELECT create_hypertable(
    'stock_moneyflow',
    'trade_date',
    chunk_time_interval => INTERVAL '30 days',
    if_not_exists => TRUE
);

-- ETF日线转换为超表
SELECT create_hypertable(
    'etf_daily',
    'trade_date',
    chunk_time_interval => INTERVAL '7 days',
    if_not_exists => TRUE
);

-- ETF分钟线转换为超表
SELECT create_hypertable(
    'etf_minute',
    'trade_time',
    chunk_time_interval => INTERVAL '1 day',
    if_not_exists => TRUE
);

-- ETF复权因子转换为超表
SELECT create_hypertable(
    'fund_adj_factor',
    'trade_date',
    chunk_time_interval => INTERVAL '180 days',
    if_not_exists => TRUE
);

-- 指数日线转换为超表
SELECT create_hypertable(
    'index_daily',
    'trade_date',
    chunk_time_interval => INTERVAL '30 days',
    if_not_exists => TRUE
);

-- 账户绩效转换为超表
SELECT create_hypertable(
    'account_daily_performance',
    'trade_date',
    chunk_time_interval => INTERVAL '180 days',
    if_not_exists => TRUE
);

-- 策略绩效转换为超表
SELECT create_hypertable(
    'strategy_daily_performance',
    'trade_date',
    chunk_time_interval => INTERVAL '180 days',
    if_not_exists => TRUE
);

-- 信号记录转换为超表
SELECT create_hypertable(
    'signals',
    'signal_time',
    chunk_time_interval => INTERVAL '7 days',
    if_not_exists => TRUE
);

-- 信号追溯：parent_id 索引（候选→买入信号 双向查询加速，v3.4）
CREATE INDEX IF NOT EXISTS idx_signals_parent_id ON signals(parent_id);

-- 回测净值曲线转换为超表
SELECT create_hypertable(
    'backtest_equity_curves',
    'trade_date',
    chunk_time_interval => INTERVAL '180 days',
    if_not_exists => TRUE
);

-- 风控事件转换为超表
SELECT create_hypertable(
    'risk_events',
    'created_at',
    chunk_time_interval => INTERVAL '30 days',
    if_not_exists => TRUE
);

-- 因子数据转换为超表
SELECT create_hypertable(
    'factor_data',
    'trade_date',
    chunk_time_interval => INTERVAL '30 days',
    if_not_exists => TRUE
);

-- ⚠️ 2026-09-19 移除：`trade_calendar` **不做超表**（对齐现有库 dev）。
--    该表仅 2.6 万行、是**字典表**（按 `exchange`+`cal_date` 查询），分区无收益；
--    dev 中亦为普通表。
--    原语句：
--      SELECT create_hypertable('trade_calendar', 'cal_date',
--          chunk_time_interval => INTERVAL '365 days', if_not_exists => TRUE);

-- 每日市场状态标签转换为超表（v3.1 新增）
SELECT create_hypertable(
    'market_state_daily',
    'trade_date',
    chunk_time_interval => INTERVAL '90 days',
    if_not_exists => TRUE
);

-- ============================================================
-- 第四部分：索引优化
-- ============================================================

-- TimescaleDB超表索引
CREATE INDEX IF NOT EXISTS idx_stock_daily_ts_code ON stock_daily (ts_code);
CREATE INDEX IF NOT EXISTS idx_stock_daily_date ON stock_daily (trade_date DESC);
CREATE UNIQUE INDEX IF NOT EXISTS uq_stock_daily_code_date ON stock_daily(ts_code, trade_date);
CREATE INDEX IF NOT EXISTS idx_stock_daily_id ON stock_daily(id);
-- ⚠️ 2026-09-19 补：现有库（dev）对 `id` 有**唯一索引**，本脚本缺 → `id` 唯一性无保障。
--    与 `idx_stock_daily_id` 并存（一唯一一普通），与 dev 一致。
--    注：本索引也决定了 `stock_daily` **不能做超表**（唯一索引须含分区列）。
CREATE UNIQUE INDEX IF NOT EXISTS uq_stock_daily_id ON stock_daily(id);

CREATE INDEX IF NOT EXISTS idx_stock_minutes_ts_code ON stock_minutes (ts_code);
CREATE INDEX IF NOT EXISTS idx_stock_minutes_time ON stock_minutes (trade_time DESC);
CREATE INDEX IF NOT EXISTS idx_stock_minutes_freq ON stock_minutes (freq);
CREATE UNIQUE INDEX IF NOT EXISTS uq_stock_minutes_code_freq_time ON stock_minutes(ts_code, freq, trade_time);
CREATE INDEX IF NOT EXISTS idx_stock_minutes_id ON stock_minutes(id);

CREATE INDEX IF NOT EXISTS idx_stock_moneyflow_ts_code ON stock_moneyflow (ts_code);
CREATE INDEX IF NOT EXISTS idx_stock_moneyflow_date ON stock_moneyflow (trade_date DESC);
CREATE UNIQUE INDEX IF NOT EXISTS uq_stock_moneyflow_code_date ON stock_moneyflow(ts_code, trade_date);

CREATE INDEX IF NOT EXISTS idx_etf_daily_ts_code ON etf_daily (ts_code);
CREATE INDEX IF NOT EXISTS idx_etf_daily_date ON etf_daily (trade_date DESC);
CREATE INDEX IF NOT EXISTS idx_etf_minute_ts_code ON etf_minute (ts_code);
CREATE INDEX IF NOT EXISTS idx_etf_minute_time ON etf_minute (trade_time DESC);
CREATE INDEX IF NOT EXISTS idx_etf_minute_freq ON etf_minute (freq);
CREATE INDEX IF NOT EXISTS idx_index_daily_ts_code ON index_daily (ts_code);
CREATE INDEX IF NOT EXISTS idx_index_daily_date ON index_daily (trade_date DESC);

-- 补充索引
CREATE INDEX IF NOT EXISTS idx_account_daily_perf_account_date ON account_daily_performance(account_id, trade_date DESC);
CREATE INDEX IF NOT EXISTS idx_account_daily_perf_user_date ON account_daily_performance(user_id, trade_date DESC);
CREATE INDEX IF NOT EXISTS idx_strategy_daily_perf_strategy_date ON strategy_daily_performance(strategy_id, trade_date DESC);
CREATE INDEX IF NOT EXISTS idx_signals_strategy_time ON signals(strategy_id, signal_time DESC);
CREATE INDEX IF NOT EXISTS idx_signals_ts_code ON signals(ts_code);
CREATE INDEX IF NOT EXISTS idx_backtest_equity_task_date ON backtest_equity_curves(task_id, trade_date DESC);
CREATE INDEX IF NOT EXISTS idx_risk_events_created_at ON risk_events(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_risk_events_user_id ON risk_events(user_id);
CREATE INDEX IF NOT EXISTS idx_factor_data_factor_code ON factor_data(factor_code);
CREATE INDEX IF NOT EXISTS idx_factor_data_ts_code ON factor_data(ts_code);
CREATE INDEX IF NOT EXISTS idx_factor_data_date ON factor_data(trade_date DESC);
CREATE INDEX IF NOT EXISTS idx_factor_data_factor_code_date ON factor_data(factor_code, trade_date);
CREATE INDEX IF NOT EXISTS idx_trade_calendar_date ON trade_calendar(cal_date DESC);
CREATE INDEX IF NOT EXISTS idx_trade_calendar_exchange ON trade_calendar(exchange);

-- v3.1: 市场状态标签索引
CREATE INDEX IF NOT EXISTS idx_market_state_regime ON market_state_daily(trade_date, regime);
CREATE INDEX IF NOT EXISTS idx_market_state_classifier ON market_state_daily(classified_by, trade_date);

-- 外键索引（优化关联查询）
CREATE INDEX IF NOT EXISTS idx_orders_user_id ON orders(user_id);
CREATE INDEX IF NOT EXISTS idx_orders_strategy_id ON orders(strategy_id);
CREATE INDEX IF NOT EXISTS idx_orders_account_id ON orders(account_id);
CREATE INDEX IF NOT EXISTS idx_trades_order_id ON trades(order_id);
CREATE INDEX IF NOT EXISTS idx_positions_user_id ON positions(user_id);
CREATE INDEX IF NOT EXISTS idx_positions_account_id ON positions(account_id);
CREATE INDEX IF NOT EXISTS idx_strategy_runs_strategy_id ON strategy_runs(strategy_id);
CREATE INDEX IF NOT EXISTS idx_backtest_trades_task_id ON backtest_trades(task_id);
CREATE INDEX IF NOT EXISTS idx_backtest_positions_task_id ON backtest_positions(task_id);
CREATE INDEX IF NOT EXISTS idx_backtest_parameters_task_id ON backtest_parameters(task_id);
CREATE INDEX IF NOT EXISTS idx_strategy_parameters_strategy_id ON strategy_parameters(strategy_id);
CREATE INDEX IF NOT EXISTS idx_portfolio_strategies_strategy_id ON portfolio_strategies(strategy_id);
CREATE INDEX IF NOT EXISTS idx_factor_research_user_id ON factor_research(user_id);
CREATE INDEX IF NOT EXISTS idx_factor_research_status ON factor_research(status);
CREATE INDEX IF NOT EXISTS idx_factor_research_user_status ON factor_research(user_id, status);
CREATE INDEX IF NOT EXISTS idx_factor_research_factor_status ON factor_research(factor_name, status);
CREATE INDEX IF NOT EXISTS idx_factor_research_factor_code_status ON factor_research(factor_code, status);
CREATE INDEX IF NOT EXISTS idx_factor_research_created_completed ON factor_research(created_at, completed_at);
CREATE INDEX IF NOT EXISTS idx_factor_research_analysis_type ON factor_research(analysis_type);
CREATE INDEX IF NOT EXISTS idx_data_quality_checks_date ON data_quality_checks(check_date DESC);
CREATE INDEX IF NOT EXISTS idx_analysis_tasks_status ON analysis_tasks(status);
CREATE INDEX IF NOT EXISTS idx_workflow_tasks_workflow_id ON workflow_tasks(workflow_id);
CREATE INDEX IF NOT EXISTS idx_workflow_logs_workflow_id ON workflow_logs(workflow_id);
CREATE INDEX IF NOT EXISTS idx_file_attachments_reference ON file_attachments(reference_type, reference_id);

-- ============================================================
-- 第五部分：TimescaleDB压缩和保留策略
-- 注意：根据实际数据量调整参数
-- ============================================================

-- 启用压缩（适用于历史数据）
-- ⚠️ 2026-09-19 移除 `stock_daily` 的压缩配置与压缩策略：
--      ALTER TABLE stock_daily SET (timescaledb.compress, ...);
--      SELECT add_compression_policy('stock_daily', INTERVAL '30 days');
--    原因：`stock_daily` **已改为普通表**（见上方 `create_hypertable` 移除说明），
--    非超表无法启用压缩。dev 中 `stock_daily` 亦未压缩。

-- 1. 为stock_minutes启用压缩（7天以上的分钟数据）
ALTER TABLE stock_minutes SET (
    timescaledb.compress,
    timescaledb.compress_segmentby = 'ts_code, freq',
    timescaledb.compress_orderby = 'trade_time DESC, id'
);

SELECT add_compression_policy('stock_minutes', INTERVAL '7 days');

-- 3. 为其他超表启用压缩
ALTER TABLE stock_moneyflow SET (
    timescaledb.compress,
    timescaledb.compress_segmentby = 'ts_code',
    timescaledb.compress_orderby = 'trade_date DESC, id'
);
SELECT add_compression_policy('stock_moneyflow', INTERVAL '30 days');

ALTER TABLE stock_daily_basic SET (
    timescaledb.compress,
    timescaledb.compress_segmentby = 'ts_code',
    timescaledb.compress_orderby = 'trade_date DESC, id'
);
SELECT add_compression_policy('stock_daily_basic', INTERVAL '30 days');

ALTER TABLE stock_daily_limit SET (
    timescaledb.compress,
    timescaledb.compress_segmentby = 'ts_code',
    timescaledb.compress_orderby = 'trade_date DESC, id'
);
SELECT add_compression_policy('stock_daily_limit', INTERVAL '30 days');

-- ⚠️ 2026-09-19 移除两条「压缩策略」：
--      SELECT add_compression_policy('etf_daily',   INTERVAL '30 days');
--      SELECT add_compression_policy('index_daily', INTERVAL '30 days');
--    原因：本脚本只对 **5 张**超表启用压缩（`stock_daily` / `stock_minutes` /
--    `stock_moneyflow` / `stock_daily_basic` / `stock_daily_limit`，且各自显式配了
--    `compress_segmentby` / `compress_orderby`）；`etf_daily` 与 `index_daily`
--    **从未启用压缩**，却给它们加策略 → 建库时中断：
--      columnstore not enabled on hypertable "etf_daily"
--    现有库（dev）中这两张表亦**未压缩**，故按现网口径移除策略（复制粘贴遗留）。
--    若日后确需压缩，须先补 `ALTER TABLE <tbl> SET (timescaledb.compress,
--    timescaledb.compress_segmentby='...', timescaledb.compress_orderby='...')`。

-- 4. 数据保留策略（自动删除旧数据）
-- 🔴 2026-09-19 **整段移除**（原 3 条）：
--      SELECT add_retention_policy('stock_minutes',  INTERVAL '3 years');
--      SELECT add_retention_policy('stock_daily',    INTERVAL '10 years');
--      SELECT add_retention_policy('stock_moneyflow', INTERVAL '2 years');
--
--    原因：**现有库 dev 上一条保留策略都没有**（实测 `timescaledb_information.jobs`
--    只有 4 条 `policy_compression` + 作业历史 + 遥测）。
--    若按本脚本重建，会创建**每天运行的后台作业自动删数据**：
--      · `stock_moneyflow` drop_after=2 年 —— 而 dev 存有 **约 7 年 / 1,400 万行**
--        → 装载完成后会被逐步删除约 5 年历史（**静默数据丢失**）
--      · `stock_minutes` drop_after=3 年（该表当前为空，无实际影响）
--      · `stock_daily` 已改为普通表，保留策略对其本就无效
--
--    如确需生命周期管理，应作为**独立的数据治理决策**显式开启，
--    而不是夹在建表脚本里默认生效。

-- ============================================================
-- 第六部分：触发器函数（用于自动更新时间）
-- ============================================================

-- 自动更新时间的触发器函数
CREATE OR REPLACE FUNCTION update_modified_column()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

-- 为需要更新时间的表添加触发器
CREATE TRIGGER update_sys_users_modtime BEFORE UPDATE ON sys_users FOR EACH ROW EXECUTE FUNCTION update_modified_column();
CREATE TRIGGER update_stock_basic_modtime BEFORE UPDATE ON stock_basic FOR EACH ROW EXECUTE FUNCTION update_modified_column();
CREATE TRIGGER update_stock_company_modtime BEFORE UPDATE ON stock_company FOR EACH ROW EXECUTE FUNCTION update_modified_column();
CREATE TRIGGER update_strategies_modtime BEFORE UPDATE ON strategies FOR EACH ROW EXECUTE FUNCTION update_modified_column();
CREATE TRIGGER update_orders_modtime BEFORE UPDATE ON orders FOR EACH ROW EXECUTE FUNCTION update_modified_column();
CREATE TRIGGER update_accounts_modtime BEFORE UPDATE ON accounts FOR EACH ROW EXECUTE FUNCTION update_modified_column();
CREATE TRIGGER update_baskets_modtime BEFORE UPDATE ON baskets FOR EACH ROW EXECUTE FUNCTION update_modified_column();
CREATE TRIGGER update_system_configs_modtime BEFORE UPDATE ON system_configs FOR EACH ROW EXECUTE FUNCTION update_modified_column();
CREATE TRIGGER update_scheduled_tasks_modtime BEFORE UPDATE ON scheduled_tasks FOR EACH ROW EXECUTE FUNCTION update_modified_column();
CREATE TRIGGER update_sys_roles_modtime BEFORE UPDATE ON sys_roles FOR EACH ROW EXECUTE FUNCTION update_modified_column();
CREATE TRIGGER update_user_preferences_modtime BEFORE UPDATE ON user_preferences FOR EACH ROW EXECUTE FUNCTION update_modified_column();
CREATE TRIGGER update_license_keys_modtime BEFORE UPDATE ON license_keys FOR EACH ROW EXECUTE FUNCTION update_modified_column();
CREATE TRIGGER update_strategy_parameters_modtime BEFORE UPDATE ON strategy_parameters FOR EACH ROW EXECUTE FUNCTION update_modified_column();
CREATE TRIGGER update_portfolio_strategies_modtime BEFORE UPDATE ON portfolio_strategies FOR EACH ROW EXECUTE FUNCTION update_modified_column();
CREATE TRIGGER update_trade_instructions_modtime BEFORE UPDATE ON trade_instructions FOR EACH ROW EXECUTE FUNCTION update_modified_column();
CREATE TRIGGER update_order_templates_modtime BEFORE UPDATE ON order_templates FOR EACH ROW EXECUTE FUNCTION update_modified_column();
CREATE TRIGGER update_backtest_tasks_modtime BEFORE UPDATE ON backtest_tasks FOR EACH ROW EXECUTE FUNCTION update_modified_column();
CREATE TRIGGER update_backtest_scenarios_modtime BEFORE UPDATE ON backtest_scenarios FOR EACH ROW EXECUTE FUNCTION update_modified_column();
CREATE TRIGGER update_factor_definitions_modtime BEFORE UPDATE ON factor_definitions FOR EACH ROW EXECUTE FUNCTION update_modified_column();
CREATE TRIGGER update_analysis_reports_modtime BEFORE UPDATE ON analysis_reports FOR EACH ROW EXECUTE FUNCTION update_modified_column();
CREATE TRIGGER update_analysis_templates_modtime BEFORE UPDATE ON analysis_templates FOR EACH ROW EXECUTE FUNCTION update_modified_column();
CREATE TRIGGER update_monitor_tasks_modtime BEFORE UPDATE ON monitor_tasks FOR EACH ROW EXECUTE FUNCTION update_modified_column();
CREATE TRIGGER update_alert_templates_modtime BEFORE UPDATE ON alert_templates FOR EACH ROW EXECUTE FUNCTION update_modified_column();
CREATE TRIGGER update_workflow_tasks_modtime BEFORE UPDATE ON workflow_tasks FOR EACH ROW EXECUTE FUNCTION update_modified_column();
CREATE TRIGGER update_factor_research_modtime BEFORE UPDATE ON factor_research FOR EACH ROW EXECUTE FUNCTION update_modified_column();

-- 因子研究表触发器
CREATE OR REPLACE FUNCTION update_factor_research_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = CURRENT_TIMESTAMP;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER trigger_update_factor_research_updated_at
    BEFORE UPDATE ON factor_research
    FOR EACH ROW
    EXECUTE FUNCTION update_factor_research_updated_at();

-- 状态变更触发器（记录状态变更时间）
CREATE OR REPLACE FUNCTION update_factor_research_status_timestamps()
RETURNS TRIGGER AS $$
BEGIN
    -- 如果状态变为running，设置started_at
    IF NEW.status = 'running' AND (OLD.status != 'running' OR OLD.status IS NULL) THEN
        NEW.started_at = CURRENT_TIMESTAMP;
    END IF;

    -- 如果状态变为completed, failed, cancelled，设置completed_at
    IF NEW.status IN ('completed', 'failed', 'cancelled') AND
       OLD.status NOT IN ('completed', 'failed', 'cancelled') THEN
        NEW.completed_at = CURRENT_TIMESTAMP;
    END IF;

    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER trigger_update_factor_research_status_timestamps
    BEFORE UPDATE ON factor_research
    FOR EACH ROW
    EXECUTE FUNCTION update_factor_research_status_timestamps();

-- ============================================================
-- 第七部分：视图和物化视图（用于性能优化）
-- ============================================================

-- ⚠️ 2026-09-19 移除两个视图对象（对齐现有库 dev）：
--    · `CREATE VIEW v_near_up_limit`（依赖 stock_daily_limit；dev 中不存在）
--    · `CREATE MATERIALIZED VIEW mv_consecutive_limit_up`（dev 中不存在，
--       且物化视图需定期 REFRESH，否则读到陈旧数据）
--    两对象在 dev 上**均无**，保留会造出「无人维护」的对象。

-- ⚠️ 2026-09-19 补：现有库（dev）有 `daily_basic` 视图（`stock_daily_basic` 的直读封装），
--    本脚本原先缺 → 任何 `FROM daily_basic` 的查询在按本脚本建的库上都会失败。
CREATE OR REPLACE VIEW daily_basic AS
SELECT id, ts_code, trade_date, close,
       turnover_rate, turnover_rate_f, volume_ratio,
       pe, pe_ttm, pb, ps, ps_ttm, dv_ratio, dv_ttm,
       total_share, float_share, free_share, total_mv, circ_mv,
       created_at, updated_at
FROM stock_daily_basic;

-- 创建股票基本信息视图
CREATE VIEW v_stock_info AS
SELECT
    b.ts_code,
    b.symbol,
    b.name,
    b.industry,
    b.market,
    b.exchange,
    b.list_date,
    c.com_name,
    c.chairman,
    c.province,
    c.city
FROM stock_basic b
LEFT JOIN stock_company c ON b.ts_code = c.ts_code;

-- 创建策略绩效概览视图
CREATE VIEW v_strategy_performance_overview AS
SELECT
    s.id as strategy_id,
    s.name as strategy_name,
    s.status as strategy_status,
    COUNT(DISTINCT sr.id) as total_runs,
    MAX(sr.started_at) as last_run_time,
    AVG(sdp.daily_return) as avg_daily_return,
    MAX(sdp.total_return) as total_return,
    MIN(sdp.max_drawdown) as max_drawdown
FROM strategies s
LEFT JOIN strategy_runs sr ON s.id = sr.strategy_id
LEFT JOIN strategy_daily_performance sdp ON s.id = sdp.strategy_id
GROUP BY s.id, s.name, s.status;

-- 创建账户资产概览视图
CREATE VIEW v_account_asset_overview AS
SELECT
    a.id as account_id,
    a.account_number,
    a.account_name,
    a.total_balance,
    a.available_balance,
    a.market_value,
    COUNT(DISTINCT p.ts_code) as positions_count,
    SUM(p.pnl) as total_pnl
FROM accounts a
LEFT JOIN positions p ON a.id = p.account_id
WHERE a.is_deleted = 0
GROUP BY a.id, a.account_number, a.account_name, a.total_balance, a.available_balance, a.market_value;

-- ============================================================
-- 第八部分：最终检查和更新
-- ============================================================

-- 更新数据库统计信息（提高查询计划器性能）
ANALYZE;

-- 验证表创建完整性
DO $$
DECLARE
    expected_tables INT := 70; -- 预期的表数量
    actual_tables INT;
BEGIN
    SELECT COUNT(*) INTO actual_tables
    FROM information_schema.tables
    WHERE table_schema = 'public'
      AND table_type = 'BASE TABLE';

    RAISE NOTICE '===================================================';
    RAISE NOTICE '数据库表完整性检查';
    RAISE NOTICE '预期表数量: %', expected_tables;
    RAISE NOTICE '实际表数量: %', actual_tables;

    IF actual_tables >= expected_tables THEN
        RAISE NOTICE '✓ 表创建完整性检查通过';
    ELSE
        RAISE WARNING '⚠ 表数量不足，请检查缺失的表';
    END IF;

    -- 检查关键表是否存在
    PERFORM 1 FROM information_schema.tables WHERE table_name = 'accounts';
    IF FOUND THEN
        RAISE NOTICE '✓ accounts 表存在';
    ELSE
        RAISE WARNING '⚠ accounts 表缺失';
    END IF;

    PERFORM 1 FROM information_schema.tables WHERE table_name = 'system_configs';
    IF FOUND THEN
        RAISE NOTICE '✓ system_configs 表存在';
    ELSE
        RAISE WARNING '⚠ system_configs 表缺失';
    END IF;

    PERFORM 1 FROM information_schema.tables WHERE table_name = 'factor_definitions';
    IF FOUND THEN
        RAISE NOTICE '✓ factor_definitions 表存在';
    ELSE
        RAISE WARNING '⚠ factor_definitions 表缺失';
    END IF;

    PERFORM 1 FROM information_schema.tables WHERE table_name = 'analysis_reports';
    IF FOUND THEN
        RAISE NOTICE '✓ analysis_reports 表存在';
    ELSE
        RAISE WARNING '⚠ analysis_reports 表缺失';
    END IF;

    PERFORM 1 FROM information_schema.tables WHERE table_name = 'market_state_daily';
    IF FOUND THEN
        RAISE NOTICE '✓ market_state_daily 表存在（v3.1）';
    ELSE
        RAISE WARNING '⚠ market_state_daily 表缺失';
    END IF;

    RAISE NOTICE '===================================================';
    RAISE NOTICE '量化交易系统数据库创建完成！';
    RAISE NOTICE '数据库名称: quant_trading';
    RAISE NOTICE 'PostgreSQL版本: 14+';
    RAISE NOTICE 'TimescaleDB版本: 2.10+';
    RAISE NOTICE '创建表数量: %张表（包含关系表和时序表）', actual_tables;
    RAISE NOTICE '超表数量: 21 张（含 v3.1 market_state_daily）';
    RAISE NOTICE '===================================================';
    RAISE NOTICE '重要提醒:';
    RAISE NOTICE '1. 请根据实际硬件配置调整分区间隔和压缩策略';
    RAISE NOTICE '2. 定期运行ANALYZE命令更新统计信息';
    RAISE NOTICE '3. 监控TimescaleDB分区大小和压缩率';
    RAISE NOTICE '4. 根据需要调整数据保留策略';
    RAISE NOTICE '===================================================';
END
$$;

-- ============================================================
-- 脚本执行完成
-- ============================================================

-- ============================================================
-- 新增数据类型建表（业绩预告/快报/分红/财务指标/审计/主营/ETF份额）
-- ============================================================

-- 业绩预告数据表
CREATE TABLE stock_forecasts (
    id VARCHAR(36) PRIMARY KEY,
    ts_code VARCHAR(20) NOT NULL,
    ann_date TIMESTAMPTZ NOT NULL,
    end_date TIMESTAMPTZ NOT NULL,
    type VARCHAR(10),
    p_change_min NUMERIC(18,6),
    p_change_max NUMERIC(18,6),
    net_profit_min NUMERIC(18,4),
    net_profit_max NUMERIC(18,4),
    last_parent_net NUMERIC(18,4),
    first_ann_date TIMESTAMPTZ,
    summary TEXT,
    change_reason TEXT,
    update_flag VARCHAR(10),
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (ts_code, ann_date)
);
COMMENT ON TABLE stock_forecasts IS '业绩预告数据';
COMMENT ON COLUMN stock_forecasts.ts_code IS 'TS代码';
COMMENT ON COLUMN stock_forecasts.ann_date IS '公告日期';
COMMENT ON COLUMN stock_forecasts.end_date IS '报告期';
COMMENT ON COLUMN stock_forecasts.type IS '预告类型';
COMMENT ON COLUMN stock_forecasts.p_change_min IS '净利润变动下限(%)';
COMMENT ON COLUMN stock_forecasts.p_change_max IS '净利润变动上限(%)';
COMMENT ON COLUMN stock_forecasts.net_profit_min IS '净利润下限';
COMMENT ON COLUMN stock_forecasts.net_profit_max IS '净利润上限';
COMMENT ON COLUMN stock_forecasts.last_parent_net IS '上年同期净利润';
COMMENT ON COLUMN stock_forecasts.summary IS '业绩变动摘要';
COMMENT ON COLUMN stock_forecasts.change_reason IS '业绩变动原因';
CREATE INDEX idx_stock_forecasts_ts_code ON stock_forecasts(ts_code);
CREATE INDEX idx_stock_forecasts_ann_date ON stock_forecasts(ann_date);
CREATE UNIQUE INDEX IF NOT EXISTS uq_forecasts_ts_ann ON stock_forecasts(ts_code, ann_date);


-- 业绩快报数据表
CREATE TABLE stock_expresses (
    id VARCHAR(36) PRIMARY KEY,
    ts_code VARCHAR(20) NOT NULL,
    ann_date TIMESTAMPTZ NOT NULL,
    end_date TIMESTAMPTZ NOT NULL,
    revenue NUMERIC(18,4),
    operate_profit NUMERIC(18,4),
    total_profit NUMERIC(18,4),
    n_income NUMERIC(18,4),
    total_assets NUMERIC(18,4),
    total_hldr_eqy_exc_min_int NUMERIC(18,4),
    diluted_eps NUMERIC(18,6),
    yoy_eps NUMERIC(16,4),
    yoy_net_profit NUMERIC(16,4),
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (ts_code, ann_date)
);
COMMENT ON TABLE stock_expresses IS '业绩快报数据';
COMMENT ON COLUMN stock_expresses.ts_code IS 'TS代码';
COMMENT ON COLUMN stock_expresses.ann_date IS '公告日期';
COMMENT ON COLUMN stock_expresses.end_date IS '报告期';
COMMENT ON COLUMN stock_expresses.revenue IS '营业收入';
COMMENT ON COLUMN stock_expresses.operate_profit IS '营业利润';
COMMENT ON COLUMN stock_expresses.total_profit IS '利润总额';
COMMENT ON COLUMN stock_expresses.n_income IS '净利润';
COMMENT ON COLUMN stock_expresses.total_assets IS '总资产';
COMMENT ON COLUMN stock_expresses.total_hldr_eqy_exc_min_int IS '股东权益';
COMMENT ON COLUMN stock_expresses.diluted_eps IS '稀释每股收益';
COMMENT ON COLUMN stock_expresses.yoy_eps IS 'EPS同比(%)';
COMMENT ON COLUMN stock_expresses.yoy_net_profit IS '净利润同比(%)';
CREATE INDEX idx_stock_expresses_ts_code ON stock_expresses(ts_code);
CREATE INDEX idx_stock_expresses_ann_date ON stock_expresses(ann_date);
CREATE UNIQUE INDEX IF NOT EXISTS uq_expresses_ts_ann ON stock_expresses(ts_code, ann_date);


-- 分红送股数据表
CREATE TABLE stock_dividends (
    id VARCHAR(36) PRIMARY KEY,
    ts_code VARCHAR(20) NOT NULL,
    ann_date TIMESTAMPTZ,
    end_date TIMESTAMPTZ,
    div_proc TEXT,
    stk_div NUMERIC(18,4),
    stk_bo_rate NUMERIC(18,6),
    stk_co_rate NUMERIC(18,6),
    cash_div NUMERIC(18,4),
    cash_div_tax NUMERIC(18,4),
    record_date TIMESTAMPTZ,
    ex_date TIMESTAMPTZ,
    pay_date TIMESTAMPTZ,
    div_listdate TIMESTAMPTZ,
    imp_ann_date TIMESTAMPTZ,
    base_share NUMERIC(18,4),
    base_vol NUMERIC(18,4),
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (ts_code, ann_date, div_proc)
);
COMMENT ON TABLE stock_dividends IS '分红送股数据';
COMMENT ON COLUMN stock_dividends.ts_code IS 'TS代码';
COMMENT ON COLUMN stock_dividends.ann_date IS '公告日期';
COMMENT ON COLUMN stock_dividends.end_date IS '报告期';
COMMENT ON COLUMN stock_dividends.div_proc IS '分红预案';
COMMENT ON COLUMN stock_dividends.stk_div IS '每股送转';
COMMENT ON COLUMN stock_dividends.cash_div IS '每股分红';
COMMENT ON COLUMN stock_dividends.record_date IS '股权登记日';
COMMENT ON COLUMN stock_dividends.ex_date IS '除权除息日';
COMMENT ON COLUMN stock_dividends.pay_date IS '派息日';
COMMENT ON COLUMN stock_dividends.div_listdate IS '分红实施公告日';
COMMENT ON COLUMN stock_dividends.imp_ann_date IS '实施公告日';
COMMENT ON COLUMN stock_dividends.base_share IS '基准股本';
COMMENT ON COLUMN stock_dividends.base_vol IS '基准成交量';
CREATE INDEX idx_stock_dividends_ts_code ON stock_dividends(ts_code);
CREATE INDEX idx_stock_dividends_ann_date ON stock_dividends(ann_date);
CREATE UNIQUE INDEX IF NOT EXISTS uq_dividends_unique ON stock_dividends(ts_code, ann_date, div_proc);


-- 财务指标数据表
CREATE TABLE stock_fina_indicators (
    id VARCHAR(36) PRIMARY KEY,
    ts_code VARCHAR(20) NOT NULL,
    ann_date TIMESTAMPTZ,
    end_date TIMESTAMPTZ NOT NULL,
    eps NUMERIC(18,4),
    roe NUMERIC(16,4),
    roa NUMERIC(16,4),
    roic NUMERIC(16,4),
    grossprofit_margin NUMERIC(16,4),
    netprofit_margin NUMERIC(16,4),
    debt_to_assets NUMERIC(16,4),
    current_ratio NUMERIC(16,4),
    quick_ratio NUMERIC(16,4),
    assets_turn NUMERIC(16,4),
    op_cycle NUMERIC(18,4),
    turnover_days NUMERIC(18,4),
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (ts_code, end_date)
);
COMMENT ON TABLE stock_fina_indicators IS '财务指标数据';
COMMENT ON COLUMN stock_fina_indicators.ts_code IS 'TS代码';
COMMENT ON COLUMN stock_fina_indicators.ann_date IS '公告日期';
COMMENT ON COLUMN stock_fina_indicators.end_date IS '报告期';
COMMENT ON COLUMN stock_fina_indicators.eps IS '每股收益';
COMMENT ON COLUMN stock_fina_indicators.roe IS '净资产收益率(%)';
COMMENT ON COLUMN stock_fina_indicators.roa IS '总资产收益率(%)';
COMMENT ON COLUMN stock_fina_indicators.grossprofit_margin IS '毛利率(%)';
COMMENT ON COLUMN stock_fina_indicators.netprofit_margin IS '净利率(%)';
COMMENT ON COLUMN stock_fina_indicators.debt_to_assets IS '资产负债率(%)';
CREATE INDEX idx_stock_fina_indicators_ts_code ON stock_fina_indicators(ts_code);
CREATE INDEX idx_stock_fina_indicators_ann_date ON stock_fina_indicators(ann_date);
CREATE UNIQUE INDEX IF NOT EXISTS uq_fina_indicator_unique ON stock_fina_indicators(ts_code, end_date);


-- 审计意见数据表
CREATE TABLE stock_audit_opinions (
    id VARCHAR(36) PRIMARY KEY,
    ts_code VARCHAR(20) NOT NULL,
    ann_date TIMESTAMPTZ,
    end_date TIMESTAMPTZ NOT NULL,
    audit_result VARCHAR(200),
    audit_fees NUMERIC(18,4),
    audit_agency VARCHAR(200),
    audit_sign VARCHAR(100),
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (ts_code, end_date)
);
COMMENT ON TABLE stock_audit_opinions IS '审计意见数据';
COMMENT ON COLUMN stock_audit_opinions.ts_code IS 'TS代码';
COMMENT ON COLUMN stock_audit_opinions.ann_date IS '公告日期';
COMMENT ON COLUMN stock_audit_opinions.end_date IS '报告期';
COMMENT ON COLUMN stock_audit_opinions.audit_result IS '审计结果';
COMMENT ON COLUMN stock_audit_opinions.audit_fees IS '审计费用';
COMMENT ON COLUMN stock_audit_opinions.audit_agency IS '会计师事务所';
COMMENT ON COLUMN stock_audit_opinions.audit_sign IS '签字会计师';
CREATE INDEX idx_stock_audit_opinions_ts_code ON stock_audit_opinions(ts_code);
CREATE INDEX idx_stock_audit_opinions_ann_date ON stock_audit_opinions(ann_date);
CREATE UNIQUE INDEX IF NOT EXISTS uq_audit_opinion_unique ON stock_audit_opinions(ts_code, end_date);


-- 主营业务构成数据表
CREATE TABLE stock_business_incomes (
    id VARCHAR(36) PRIMARY KEY,
    ts_code VARCHAR(20) NOT NULL,
    end_date TIMESTAMPTZ NOT NULL,
    bz_item VARCHAR(200),
    bz_code VARCHAR(10),
    bz_sales NUMERIC(18,4),
    bz_profit NUMERIC(18,4),
    bz_cost NUMERIC(18,4),
    curr_type VARCHAR(10),
    type VARCHAR(5),
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (ts_code, end_date, bz_item, bz_code)
);
COMMENT ON TABLE stock_business_incomes IS '主营业务构成数据';
COMMENT ON COLUMN stock_business_incomes.ts_code IS 'TS代码';
COMMENT ON COLUMN stock_business_incomes.end_date IS '报告期';
COMMENT ON COLUMN stock_business_incomes.bz_item IS '主营业务项目';
COMMENT ON COLUMN stock_business_incomes.bz_code IS '来源类型(P产品/D地区/I行业)';
COMMENT ON COLUMN stock_business_incomes.bz_sales IS '主营收入';
COMMENT ON COLUMN stock_business_incomes.bz_profit IS '主营利润';
COMMENT ON COLUMN stock_business_incomes.bz_cost IS '主营成本';
COMMENT ON COLUMN stock_business_incomes.curr_type IS '货币代码';
COMMENT ON COLUMN stock_business_incomes.type IS '类型(P/D/I)';
CREATE INDEX idx_stock_business_incomes_ts_code ON stock_business_incomes(ts_code);
CREATE UNIQUE INDEX IF NOT EXISTS uq_biz_income_unique ON stock_business_incomes(ts_code, end_date, bz_item, bz_code);


-- ETF份额数据表
CREATE TABLE etf_shares (
    id VARCHAR(36) PRIMARY KEY,
    ts_code VARCHAR(20) NOT NULL,
    trade_date TIMESTAMPTZ NOT NULL,
    fund_size NUMERIC(18,4),
    fund_vol NUMERIC(18,4),
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (ts_code, trade_date)
);
COMMENT ON TABLE etf_shares IS 'ETF份额数据';
COMMENT ON COLUMN etf_shares.ts_code IS 'ETF代码';
COMMENT ON COLUMN etf_shares.trade_date IS '交易日期';
COMMENT ON COLUMN etf_shares.fund_size IS '基金规模(份)';
COMMENT ON COLUMN etf_shares.fund_vol IS '基金份额变动';
CREATE INDEX idx_etf_shares_ts_code ON etf_shares(ts_code);
CREATE INDEX idx_etf_shares_trade_date ON etf_shares(trade_date);
CREATE UNIQUE INDEX IF NOT EXISTS uq_etf_share_unique ON etf_shares(ts_code, trade_date);



-- 股票停复牌信息表 (Tushare suspend_d 接口)
CREATE TABLE stock_suspend_info (
    id VARCHAR(36) PRIMARY KEY,
    ts_code VARCHAR(20) NOT NULL,
    trade_date TIMESTAMPTZ NOT NULL,
    suspend_timing VARCHAR(100),
    suspend_type VARCHAR(2) NOT NULL,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (ts_code, trade_date, suspend_type)
);
COMMENT ON TABLE stock_suspend_info IS '股票停复牌信息（每日）';
COMMENT ON COLUMN stock_suspend_info.ts_code IS 'TS代码';
COMMENT ON COLUMN stock_suspend_info.trade_date IS '停复牌日期';
COMMENT ON COLUMN stock_suspend_info.suspend_timing IS '日内停牌时间段';
COMMENT ON COLUMN stock_suspend_info.suspend_type IS '停复牌类型：S-停牌，R-复牌';
CREATE INDEX idx_stock_suspend_info_ts_code ON stock_suspend_info(ts_code);
CREATE INDEX idx_stock_suspend_info_trade_date ON stock_suspend_info(trade_date);

-- 沪深港通股票列表
CREATE TABLE stock_hsgt (
    id VARCHAR(36) PRIMARY KEY,
    ts_code VARCHAR(20) NOT NULL,
    trade_date DATE NOT NULL,
    type VARCHAR(5) NOT NULL,
    name VARCHAR(100),
    type_name VARCHAR(50),
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (ts_code, trade_date, type)
);
CREATE INDEX idx_stock_hsgt_ts_code ON stock_hsgt(ts_code);
CREATE INDEX idx_stock_hsgt_type ON stock_hsgt(type);

COMMENT ON TABLE stock_hsgt IS '沪深港通股票列表（Tushare stock_hsgt 接口）';
COMMENT ON COLUMN stock_hsgt.ts_code IS '股票代码';
COMMENT ON COLUMN stock_hsgt.trade_date IS '交易日期';
COMMENT ON COLUMN stock_hsgt.type IS '类型: HK_SZ(深股通)/SZ_HK(港股通深)/HK_SH(沪股通)/SH_HK(港股通沪)';
COMMENT ON COLUMN stock_hsgt.name IS '股票名称';
COMMENT ON COLUMN stock_hsgt.type_name IS '类型名称: 深股通/港股通深/沪股通/港股通沪';

-- ST风险警示板股票
CREATE TABLE stock_st_risk (
    id VARCHAR(36) PRIMARY KEY,
    ts_code VARCHAR(20) NOT NULL,
    name VARCHAR(100),
    pub_date DATE,
    imp_date DATE NOT NULL,
    st_type VARCHAR(10),
    st_reason VARCHAR(500),
    st_explain TEXT,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (ts_code, imp_date)
);
CREATE INDEX idx_stock_st_risk_ts_code ON stock_st_risk(ts_code);

COMMENT ON TABLE stock_st_risk IS 'ST风险警示板股票列表（Tushare st 接口）';
COMMENT ON COLUMN stock_st_risk.ts_code IS '股票代码';
COMMENT ON COLUMN stock_st_risk.name IS '股票名称';
COMMENT ON COLUMN stock_st_risk.pub_date IS '发布日期';
COMMENT ON COLUMN stock_st_risk.imp_date IS '实施日期';
COMMENT ON COLUMN stock_st_risk.st_type IS 'ST类型（ST/*ST等）';
COMMENT ON COLUMN stock_st_risk.st_reason IS 'ST变更原因';
COMMENT ON COLUMN stock_st_risk.st_explain IS 'ST变更详细原因';

-- 财报披露日期
CREATE TABLE financial_disclosure_dates (
    id VARCHAR(36) PRIMARY KEY,
    ts_code VARCHAR(20) NOT NULL,
    ann_date DATE,
    end_date DATE NOT NULL,
    pre_date DATE,
    actual_date DATE,
    modify_date VARCHAR(500),
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (ts_code, end_date)
);
CREATE INDEX idx_disclosure_dates_ts_code ON financial_disclosure_dates(ts_code);
CREATE INDEX idx_disclosure_dates_end_date ON financial_disclosure_dates(end_date);

COMMENT ON TABLE financial_disclosure_dates IS '财报披露日期表（Tushare disclosure_date 接口）';
COMMENT ON COLUMN financial_disclosure_dates.ts_code IS 'TS股票代码';
COMMENT ON COLUMN financial_disclosure_dates.ann_date IS '最新披露公告日';
COMMENT ON COLUMN financial_disclosure_dates.end_date IS '报告期（每个季度最后一天，如20250630表示中报）';
COMMENT ON COLUMN financial_disclosure_dates.pre_date IS '预计披露日期';
COMMENT ON COLUMN financial_disclosure_dates.actual_date IS '实际披露日期';
COMMENT ON COLUMN financial_disclosure_dates.modify_date IS '披露日期修正记录';

-- 限售股解禁
CREATE TABLE stock_share_float (
    id VARCHAR(36) PRIMARY KEY,
    ts_code VARCHAR(20) NOT NULL,
    ann_date DATE,
    float_date DATE NOT NULL,
    float_share NUMERIC(18, 2),
    float_ratio NUMERIC(18, 6),  -- 2026-11-10 放宽：源值可超 10^4，原 (8,4) 整批溢出
    holder_name VARCHAR(200),
    share_type VARCHAR(50),
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (ts_code, ann_date, float_date, holder_name)
);
CREATE INDEX idx_share_float_ts_code ON stock_share_float(ts_code);
CREATE INDEX idx_share_float_date ON stock_share_float(float_date);

COMMENT ON TABLE stock_share_float IS '限售股解禁表（Tushare share_float 接口）';
COMMENT ON COLUMN stock_share_float.ts_code IS 'TS股票代码';
COMMENT ON COLUMN stock_share_float.ann_date IS '公告日期';
COMMENT ON COLUMN stock_share_float.float_date IS '解禁日期';
COMMENT ON COLUMN stock_share_float.float_share IS '解禁流通股份（股）';
COMMENT ON COLUMN stock_share_float.float_ratio IS '解禁股份占总股本比率';
COMMENT ON COLUMN stock_share_float.holder_name IS '股东名称';
COMMENT ON COLUMN stock_share_float.share_type IS '股份类型';

-- 股东人数
CREATE TABLE stock_stk_holdernumber (
    id VARCHAR(36) PRIMARY KEY,
    ts_code VARCHAR(20) NOT NULL,
    ann_date DATE,
    end_date DATE NOT NULL,
    holder_num INT,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (ts_code, ann_date, end_date)
);
CREATE INDEX idx_holdernumber_ts_code ON stock_stk_holdernumber(ts_code);

COMMENT ON TABLE stock_stk_holdernumber IS '股东人数表（Tushare stk_holdernumber 接口）';
COMMENT ON COLUMN stock_stk_holdernumber.ts_code IS 'TS股票代码';
COMMENT ON COLUMN stock_stk_holdernumber.ann_date IS '公告日期';
COMMENT ON COLUMN stock_stk_holdernumber.end_date IS '截止日期';
COMMENT ON COLUMN stock_stk_holdernumber.holder_num IS '股东户数';

-- 前十大股东
CREATE TABLE stock_top10_holders (
    id VARCHAR(36) PRIMARY KEY,
    ts_code VARCHAR(20) NOT NULL,
    ann_date DATE,
    end_date DATE NOT NULL,
    holder_name VARCHAR(200) NOT NULL,
    hold_amount NUMERIC(18, 2),
    hold_ratio NUMERIC(18, 4),
    hold_float_ratio NUMERIC(18, 4),
    hold_change NUMERIC(18, 4),
    holder_type VARCHAR(50),
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (ts_code, ann_date, end_date, holder_name)
);
CREATE INDEX idx_top10_holders_ts_code ON stock_top10_holders(ts_code);

COMMENT ON TABLE stock_top10_holders IS '前十大股东表（Tushare top10_holders 接口）';
COMMENT ON COLUMN stock_top10_holders.ts_code IS 'TS股票代码';
COMMENT ON COLUMN stock_top10_holders.ann_date IS '公告日期';
COMMENT ON COLUMN stock_top10_holders.end_date IS '报告期';
COMMENT ON COLUMN stock_top10_holders.holder_name IS '股东名称';
COMMENT ON COLUMN stock_top10_holders.hold_amount IS '持有数量（股）';
COMMENT ON COLUMN stock_top10_holders.hold_ratio IS '占总股本比例(%)';
COMMENT ON COLUMN stock_top10_holders.hold_float_ratio IS '占流通股本比例(%)';
COMMENT ON COLUMN stock_top10_holders.hold_change IS '持股变动';
COMMENT ON COLUMN stock_top10_holders.holder_type IS '股东类型';

-- 前十大流通股东
CREATE TABLE stock_top10_float_holders (
    id VARCHAR(36) PRIMARY KEY,
    ts_code VARCHAR(20) NOT NULL,
    ann_date DATE,
    end_date DATE NOT NULL,
    holder_name VARCHAR(200) NOT NULL,
    hold_amount NUMERIC(18, 2),
    hold_ratio NUMERIC(18, 4),
    hold_float_ratio NUMERIC(18, 4),
    hold_change NUMERIC(18, 4),
    holder_type VARCHAR(50),
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (ts_code, ann_date, end_date, holder_name)
);
CREATE INDEX idx_top10_float_holders_ts_code ON stock_top10_float_holders(ts_code);

COMMENT ON TABLE stock_top10_float_holders IS '前十大流通股东表（Tushare top10_floatholders 接口）';
COMMENT ON COLUMN stock_top10_float_holders.ts_code IS 'TS股票代码';
COMMENT ON COLUMN stock_top10_float_holders.ann_date IS '公告日期';
COMMENT ON COLUMN stock_top10_float_holders.end_date IS '报告期';
COMMENT ON COLUMN stock_top10_float_holders.holder_name IS '股东名称';
COMMENT ON COLUMN stock_top10_float_holders.hold_amount IS '持有数量（股）';
COMMENT ON COLUMN stock_top10_float_holders.hold_ratio IS '占总股本比例(%)';
COMMENT ON COLUMN stock_top10_float_holders.hold_float_ratio IS '占流通股本比例(%)';
COMMENT ON COLUMN stock_top10_float_holders.hold_change IS '持股变动';
COMMENT ON COLUMN stock_top10_float_holders.holder_type IS '股东类型';

-- 股权质押统计
CREATE TABLE stock_pledge_stat (
    id VARCHAR(36) PRIMARY KEY,
    ts_code VARCHAR(20) NOT NULL,
    end_date DATE NOT NULL,
    pledge_count INT,
    unrest_pledge NUMERIC(18, 2),
    rest_pledge NUMERIC(18, 2),
    total_share NUMERIC(18, 2),
    pledge_ratio NUMERIC(8, 4),
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (ts_code, end_date)
);
CREATE INDEX idx_pledge_stat_ts_code ON stock_pledge_stat(ts_code);

COMMENT ON TABLE stock_pledge_stat IS '股权质押统计表（Tushare pledge_stat 接口）';
COMMENT ON COLUMN stock_pledge_stat.ts_code IS 'TS股票代码';
COMMENT ON COLUMN stock_pledge_stat.end_date IS '截止日期';
COMMENT ON COLUMN stock_pledge_stat.pledge_count IS '质押次数';
COMMENT ON COLUMN stock_pledge_stat.unrest_pledge IS '无限售股质押数量（万股）';
COMMENT ON COLUMN stock_pledge_stat.rest_pledge IS '限售股质押数量（万股）';
COMMENT ON COLUMN stock_pledge_stat.total_share IS '质押总股本（万股）';
COMMENT ON COLUMN stock_pledge_stat.pledge_ratio IS '质押比例(%)';

-- 股东增减持
CREATE TABLE stock_stk_holdertrade (
    id VARCHAR(36) PRIMARY KEY,
    ts_code VARCHAR(20) NOT NULL,
    ann_date DATE,
    holder_name VARCHAR(200) NOT NULL,
    holder_type VARCHAR(10),
    in_de VARCHAR(2),
    change_vol NUMERIC(18, 2),
    change_ratio NUMERIC(8, 4),
    after_share NUMERIC(18, 2),
    after_ratio NUMERIC(8, 4),
    avg_price NUMERIC(12, 4),
    total_share NUMERIC(18, 2),
    begin_date DATE,
    close_date DATE,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (ts_code, ann_date, holder_name, in_de)
);
CREATE INDEX idx_holdertrade_ts_code ON stock_stk_holdertrade(ts_code);
CREATE INDEX idx_holdertrade_ann_date ON stock_stk_holdertrade(ann_date);

COMMENT ON TABLE stock_stk_holdertrade IS '股东增减持表（Tushare stk_holdertrade 接口）';
COMMENT ON COLUMN stock_stk_holdertrade.ts_code IS 'TS股票代码';
COMMENT ON COLUMN stock_stk_holdertrade.ann_date IS '公告日期';
COMMENT ON COLUMN stock_stk_holdertrade.holder_name IS '股东名称';
COMMENT ON COLUMN stock_stk_holdertrade.holder_type IS '股东类型';
COMMENT ON COLUMN stock_stk_holdertrade.in_de IS '增减持方向（IN增持/DE减持）';
COMMENT ON COLUMN stock_stk_holdertrade.change_vol IS '变动数量（股）';
COMMENT ON COLUMN stock_stk_holdertrade.change_ratio IS '变动比例(%)';
COMMENT ON COLUMN stock_stk_holdertrade.after_share IS '变动后持股';
COMMENT ON COLUMN stock_stk_holdertrade.after_ratio IS '变动后持股比例(%)';
COMMENT ON COLUMN stock_stk_holdertrade.avg_price IS '增/减持均价';
COMMENT ON COLUMN stock_stk_holdertrade.total_share IS '总股本';
COMMENT ON COLUMN stock_stk_holdertrade.begin_date IS '变动开始日期';
COMMENT ON COLUMN stock_stk_holdertrade.close_date IS '变动结束日期';

-- ===================== Phase 3 新增数据类型 =====================

-- 申万行业分类
CREATE TABLE index_sw_classify (
    index_code VARCHAR(20) PRIMARY KEY,
    industry_name VARCHAR(100),
    parent_code VARCHAR(20),
    level VARCHAR(3),
    industry_code VARCHAR(20),
    is_pub VARCHAR(1),
    src VARCHAR(10),
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

COMMENT ON TABLE index_sw_classify IS '申万行业分类表（Tushare index_classify 接口）';
COMMENT ON COLUMN index_sw_classify.index_code IS '指数代码';
COMMENT ON COLUMN index_sw_classify.industry_name IS '行业名称';
COMMENT ON COLUMN index_sw_classify.parent_code IS '父级代码';
COMMENT ON COLUMN index_sw_classify.level IS '行业层级 L1/L2/L3';
COMMENT ON COLUMN index_sw_classify.industry_code IS '行业代码';
COMMENT ON COLUMN index_sw_classify.is_pub IS '是否发布指数 0/1';
COMMENT ON COLUMN index_sw_classify.src IS '指数来源 SW2014/SW2021';

-- 申万行业成分
CREATE TABLE index_sw_member (
    id VARCHAR(36) PRIMARY KEY,
    l1_code VARCHAR(20),
    l1_name VARCHAR(100),
    l2_code VARCHAR(20),
    l2_name VARCHAR(100),
    l3_code VARCHAR(20),
    l3_name VARCHAR(100),
    ts_code VARCHAR(20) NOT NULL,
    name VARCHAR(100),
    in_date DATE,
    out_date DATE,
    is_new VARCHAR(1),
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (l3_code, ts_code, in_date)
);
CREATE INDEX idx_sw_member_ts_code ON index_sw_member(ts_code);

COMMENT ON TABLE index_sw_member IS '申万行业成分表（Tushare index_member_all 接口）';
COMMENT ON COLUMN index_sw_member.l1_code IS '一级行业代码';
COMMENT ON COLUMN index_sw_member.l1_name IS '一级行业名称';
COMMENT ON COLUMN index_sw_member.l2_code IS '二级行业代码';
COMMENT ON COLUMN index_sw_member.l2_name IS '二级行业名称';
COMMENT ON COLUMN index_sw_member.l3_code IS '三级行业代码';
COMMENT ON COLUMN index_sw_member.l3_name IS '三级行业名称';
COMMENT ON COLUMN index_sw_member.ts_code IS 'TS股票代码';
COMMENT ON COLUMN index_sw_member.name IS '股票名称';
COMMENT ON COLUMN index_sw_member.in_date IS '纳入日期';
COMMENT ON COLUMN index_sw_member.out_date IS '剔除日期';
COMMENT ON COLUMN index_sw_member.is_new IS '是否最新 Y/N';

-- 大盘指数每日指标
CREATE TABLE index_dailybasic (
    id VARCHAR(36) PRIMARY KEY,
    ts_code VARCHAR(20) NOT NULL,
    trade_date DATE NOT NULL,
    total_mv NUMERIC(18, 2),
    float_mv NUMERIC(18, 2),
    total_share NUMERIC(18, 2),
    float_share NUMERIC(18, 2),
    free_share NUMERIC(18, 2),
    turnover_rate NUMERIC(8, 4),
    turnover_rate_f NUMERIC(8, 4),
    pe NUMERIC(12, 4),
    pe_ttm NUMERIC(12, 4),
    pb NUMERIC(12, 4),
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (ts_code, trade_date)
);
CREATE INDEX idx_index_dailybasic_ts_code ON index_dailybasic(ts_code);

COMMENT ON TABLE index_dailybasic IS '大盘指数每日指标表（Tushare index_dailybasic 接口）';
COMMENT ON COLUMN index_dailybasic.ts_code IS '指数代码';
COMMENT ON COLUMN index_dailybasic.trade_date IS '交易日期';
COMMENT ON COLUMN index_dailybasic.total_mv IS '总市值';
COMMENT ON COLUMN index_dailybasic.float_mv IS '流通市值';
COMMENT ON COLUMN index_dailybasic.total_share IS '总股本';
COMMENT ON COLUMN index_dailybasic.float_share IS '流通股本';
COMMENT ON COLUMN index_dailybasic.free_share IS '自由流通股本';
COMMENT ON COLUMN index_dailybasic.turnover_rate IS '换手率(%)';
COMMENT ON COLUMN index_dailybasic.turnover_rate_f IS '自由流通换手率(%)';
COMMENT ON COLUMN index_dailybasic.pe IS '市盈率';
COMMENT ON COLUMN index_dailybasic.pe_ttm IS '市盈率(TTM)';
COMMENT ON COLUMN index_dailybasic.pb IS '市净率';

-- 卖方盈利预测
CREATE TABLE stock_forecast_pro (
    id VARCHAR(36) PRIMARY KEY,
    ts_code VARCHAR(20) NOT NULL,
    name VARCHAR(100),
    report_date DATE,
    report_title VARCHAR(500),
    report_type VARCHAR(50),
    classify VARCHAR(50),
    org_name VARCHAR(200),
    author_name VARCHAR(100),
    quarter VARCHAR(10),
    op_rt NUMERIC(18, 4),
    op_pr NUMERIC(18, 4),
    tp NUMERIC(18, 4),
    np NUMERIC(18, 4),
    eps NUMERIC(12, 4),
    pe NUMERIC(12, 4),
    rd NUMERIC(8, 4),
    roe NUMERIC(8, 4),
    ev_ebitda NUMERIC(12, 4),
    rating VARCHAR(50),
    max_price NUMERIC(12, 4),
    min_price NUMERIC(12, 4),
    imp_dg VARCHAR(50),
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (ts_code, report_date, org_name, quarter)
);
CREATE INDEX idx_forecast_pro_ts_code ON stock_forecast_pro(ts_code);
CREATE INDEX idx_forecast_pro_report_date ON stock_forecast_pro(report_date);

COMMENT ON TABLE stock_forecast_pro IS '卖方盈利预测表（Tushare report_rc 接口，需8000积分）';
COMMENT ON COLUMN stock_forecast_pro.ts_code IS 'TS股票代码';
COMMENT ON COLUMN stock_forecast_pro.name IS '股票名称';
COMMENT ON COLUMN stock_forecast_pro.report_date IS '报告日期';
COMMENT ON COLUMN stock_forecast_pro.report_title IS '报告标题';
COMMENT ON COLUMN stock_forecast_pro.report_type IS '报告类型';
COMMENT ON COLUMN stock_forecast_pro.classify IS '分类';
COMMENT ON COLUMN stock_forecast_pro.org_name IS '机构名称';
COMMENT ON COLUMN stock_forecast_pro.author_name IS '作者姓名';
COMMENT ON COLUMN stock_forecast_pro.quarter IS '预测季度';
COMMENT ON COLUMN stock_forecast_pro.op_rt IS '预测营业收入';
COMMENT ON COLUMN stock_forecast_pro.op_pr IS '预测营业利润';
COMMENT ON COLUMN stock_forecast_pro.tp IS '预测利润总额';
COMMENT ON COLUMN stock_forecast_pro.np IS '预测净利润';
COMMENT ON COLUMN stock_forecast_pro.eps IS '预测每股收益';
COMMENT ON COLUMN stock_forecast_pro.pe IS '预测市盈率';
COMMENT ON COLUMN stock_forecast_pro.rd IS '预测研发费用';
COMMENT ON COLUMN stock_forecast_pro.roe IS '预测净资产收益率';
COMMENT ON COLUMN stock_forecast_pro.ev_ebitda IS '预测EV/EBITDA';
COMMENT ON COLUMN stock_forecast_pro.rating IS '评级';
COMMENT ON COLUMN stock_forecast_pro.max_price IS '目标最高价';
COMMENT ON COLUMN stock_forecast_pro.min_price IS '目标最低价';
COMMENT ON COLUMN stock_forecast_pro.imp_dg IS '隐含涨幅';

-- 沪深港通资金流向
CREATE TABLE stock_moneyflow_hsgt (
    id VARCHAR(36) PRIMARY KEY,
    trade_date DATE NOT NULL UNIQUE,
    ggt_ss NUMERIC(18, 2),
    ggt_sz NUMERIC(18, 2),
    hgt NUMERIC(18, 2),
    sgt NUMERIC(18, 2),
    north_money NUMERIC(18, 2),
    south_money NUMERIC(18, 2),
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

COMMENT ON TABLE stock_moneyflow_hsgt IS '沪深港通资金流向表（Tushare moneyflow_hsgt 接口）';
COMMENT ON COLUMN stock_moneyflow_hsgt.trade_date IS '交易日期';
COMMENT ON COLUMN stock_moneyflow_hsgt.ggt_ss IS '港股通（上海）';
COMMENT ON COLUMN stock_moneyflow_hsgt.ggt_sz IS '港股通（深圳）';
COMMENT ON COLUMN stock_moneyflow_hsgt.hgt IS '沪股通';
COMMENT ON COLUMN stock_moneyflow_hsgt.sgt IS '深股通';
COMMENT ON COLUMN stock_moneyflow_hsgt.north_money IS '北向资金';
COMMENT ON COLUMN stock_moneyflow_hsgt.south_money IS '南向资金';

-- 申万行业日线行情
CREATE TABLE index_sw_daily (
    id VARCHAR(36) PRIMARY KEY,
    ts_code VARCHAR(20) NOT NULL,
    trade_date DATE NOT NULL,
    name VARCHAR(100),
    open NUMERIC(12, 4),
    low NUMERIC(12, 4),
    high NUMERIC(12, 4),
    close NUMERIC(12, 4),
    change NUMERIC(12, 4),
    pct_change NUMERIC(8, 4),
    vol NUMERIC(18, 2),
    amount NUMERIC(18, 2),
    pe NUMERIC(12, 4),
    pb NUMERIC(12, 4),
    float_mv NUMERIC(18, 2),
    total_mv NUMERIC(18, 2),
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (ts_code, trade_date)
);
CREATE INDEX idx_sw_daily_ts_code ON index_sw_daily(ts_code);
CREATE INDEX idx_sw_daily_trade_date ON index_sw_daily(trade_date);

COMMENT ON TABLE index_sw_daily IS '申万行业日线行情表（Tushare sw_daily 接口）';
COMMENT ON COLUMN index_sw_daily.ts_code IS '行业指数代码';
COMMENT ON COLUMN index_sw_daily.trade_date IS '交易日期';
COMMENT ON COLUMN index_sw_daily.name IS '指数名称';
COMMENT ON COLUMN index_sw_daily.pe IS '市盈率';
COMMENT ON COLUMN index_sw_daily.pb IS '市净率';
COMMENT ON COLUMN index_sw_daily.float_mv IS '流通市值（万元）';
COMMENT ON COLUMN index_sw_daily.total_mv IS '总市值（万元）';

-- ------------------------------------------------------------
-- Phase 4: 指数周线 / 技术因子
-- ------------------------------------------------------------

-- 指数周线行情表
CREATE TABLE index_weekly (
    id VARCHAR(36) PRIMARY KEY,
    ts_code VARCHAR(20) NOT NULL,
    trade_date DATE NOT NULL,
    close NUMERIC(12, 4),
    open NUMERIC(12, 4),
    high NUMERIC(12, 4),
    low NUMERIC(12, 4),
    pre_close NUMERIC(12, 4),
    change NUMERIC(12, 4),
    pct_chg NUMERIC(8, 4),
    vol NUMERIC(18, 2),
    amount NUMERIC(18, 2),
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (ts_code, trade_date)
);
CREATE INDEX idx_index_weekly_ts_code ON index_weekly(ts_code);
CREATE INDEX idx_index_weekly_trade_date ON index_weekly(trade_date);

COMMENT ON TABLE index_weekly IS '指数周线行情表（Tushare index_weekly 接口）';
COMMENT ON COLUMN index_weekly.ts_code IS 'TS指数代码';
COMMENT ON COLUMN index_weekly.vol IS '成交量（手）';
COMMENT ON COLUMN index_weekly.amount IS '成交额（千元）';

-- 股票技术因子基础版表（~33列，不复权指标）
CREATE TABLE stock_factor_daily (
    id VARCHAR(36) PRIMARY KEY,
    ts_code VARCHAR(20) NOT NULL,
    trade_date DATE NOT NULL,
    close NUMERIC(18, 6),
    open NUMERIC(18, 6),
    high NUMERIC(18, 6),
    low NUMERIC(18, 6),
    pre_close NUMERIC(18, 6),
    change NUMERIC(18, 6),
    pct_change NUMERIC(8, 4),
    vol NUMERIC(18, 2),
    amount NUMERIC(18, 2),
    adj_factor NUMERIC(18, 6),
    open_hfq NUMERIC(18, 6),
    open_qfq NUMERIC(18, 6),
    close_hfq NUMERIC(18, 6),
    close_qfq NUMERIC(18, 6),
    high_hfq NUMERIC(18, 6),
    high_qfq NUMERIC(18, 6),
    low_hfq NUMERIC(18, 6),
    low_qfq NUMERIC(18, 6),
    pre_close_hfq NUMERIC(18, 6),
    pre_close_qfq NUMERIC(18, 6),
    macd_dif NUMERIC(18, 6),
    macd_dea NUMERIC(18, 6),
    macd NUMERIC(18, 6),
    kdj_k NUMERIC(18, 6),
    kdj_d NUMERIC(18, 6),
    kdj_j NUMERIC(18, 6),
    rsi_6 NUMERIC(18, 6),
    rsi_12 NUMERIC(18, 6),
    rsi_24 NUMERIC(18, 6),
    boll_upper NUMERIC(18, 6),
    boll_mid NUMERIC(18, 6),
    boll_lower NUMERIC(18, 6),
    cci NUMERIC(18, 6),
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (ts_code, trade_date)
);
CREATE INDEX idx_stock_factor_daily_ts_code ON stock_factor_daily(ts_code);
CREATE INDEX idx_stock_factor_daily_trade_date ON stock_factor_daily(trade_date);

COMMENT ON TABLE stock_factor_daily IS '股票技术因子基础版（Tushare stk_factor 接口，含MACD/KDJ/RSI/BOLL/CCI）';
COMMENT ON COLUMN stock_factor_daily.adj_factor IS '复权因子';
COMMENT ON COLUMN stock_factor_daily.open_hfq IS '开盘价（后复权）';
COMMENT ON COLUMN stock_factor_daily.open_qfq IS '开盘价（前复权）';
COMMENT ON COLUMN stock_factor_daily.macd_dif IS 'MACD DIF值';
COMMENT ON COLUMN stock_factor_daily.macd_dea IS 'MACD DEA值';
COMMENT ON COLUMN stock_factor_daily.macd IS 'MACD柱值';
COMMENT ON COLUMN stock_factor_daily.kdj_k IS 'KDJ K值';
COMMENT ON COLUMN stock_factor_daily.kdj_d IS 'KDJ D值';
COMMENT ON COLUMN stock_factor_daily.kdj_j IS 'KDJ J值';
COMMENT ON COLUMN stock_factor_daily.rsi_6 IS 'RSI 6日';
COMMENT ON COLUMN stock_factor_daily.rsi_12 IS 'RSI 12日';
COMMENT ON COLUMN stock_factor_daily.rsi_24 IS 'RSI 24日';
COMMENT ON COLUMN stock_factor_daily.boll_upper IS 'BOLL上轨';
COMMENT ON COLUMN stock_factor_daily.boll_mid IS 'BOLL中轨';
COMMENT ON COLUMN stock_factor_daily.boll_lower IS 'BOLL下轨';
COMMENT ON COLUMN stock_factor_daily.cci IS 'CCI商品通道指数';

-- 股票技术因子专业版表（200+列，含三复权版本的所有技术指标）
CREATE TABLE stock_factor_pro_daily (
    id VARCHAR(36) PRIMARY KEY,
    ts_code VARCHAR(20) NOT NULL,
    trade_date DATE NOT NULL,
    -- 基础行情
    open NUMERIC(18, 6),
    high NUMERIC(18, 6),
    low NUMERIC(18, 6),
    close NUMERIC(18, 6),
    pre_close NUMERIC(18, 6),
    change NUMERIC(18, 6),
    pct_chg NUMERIC(18, 6),   -- 2026-09-19 对齐 dev：原 NUMERIC(8,4) 偏窄
    vol NUMERIC(18, 2),
    amount NUMERIC(18, 2),
    -- 复权价格（后复权/前复权）
    open_hfq NUMERIC(18, 6),
    open_qfq NUMERIC(18, 6),
    high_hfq NUMERIC(18, 6),
    high_qfq NUMERIC(18, 6),
    low_hfq NUMERIC(18, 6),
    low_qfq NUMERIC(18, 6),
    close_hfq NUMERIC(18, 6),
    close_qfq NUMERIC(18, 6),
    pre_close_hfq NUMERIC(18, 6),
    pre_close_qfq NUMERIC(18, 6),
    -- 估值与股本
    turnover_rate NUMERIC(18, 6),   -- 2026-09-19 对齐 dev：原 NUMERIC(8,4) 偏窄
    turnover_rate_f NUMERIC(18, 6),   -- 2026-09-19 对齐 dev：原 NUMERIC(8,4) 偏窄
    volume_ratio NUMERIC(18, 6),   -- 2026-09-19 对齐 dev：原 NUMERIC(8,4) 偏窄
    pe NUMERIC(18, 6),
    pe_ttm NUMERIC(18, 6),
    pb NUMERIC(18, 6),
    ps NUMERIC(18, 6),
    ps_ttm NUMERIC(18, 6),
    dv_ratio NUMERIC(18, 6),   -- 2026-09-19 对齐 dev：原 NUMERIC(8,4) 偏窄
    dv_ttm NUMERIC(18, 6),   -- 2026-09-19 对齐 dev：原 NUMERIC(8,4) 偏窄
    total_share NUMERIC(18, 2),
    float_share NUMERIC(18, 2),
    free_share NUMERIC(18, 2),
    total_mv NUMERIC(18, 2),
    circ_mv NUMERIC(18, 2),
    adj_factor NUMERIC(18, 6),
    -- ASI 振动升降指标
    asi_bfq NUMERIC(18, 6), asi_hfq NUMERIC(18, 6), asi_qfq NUMERIC(18, 6),
    asit_bfq NUMERIC(18, 6), asit_hfq NUMERIC(18, 6), asit_qfq NUMERIC(18, 6),
    -- ATR 真实波幅
    atr_bfq NUMERIC(18, 6), atr_hfq NUMERIC(18, 6), atr_qfq NUMERIC(18, 6),
    -- BBI 多空指数
    bbi_bfq NUMERIC(18, 6), bbi_hfq NUMERIC(18, 6), bbi_qfq NUMERIC(18, 6),
    -- BIAS 乖离率
    bias1_bfq NUMERIC(18, 6), bias1_hfq NUMERIC(18, 6), bias1_qfq NUMERIC(18, 6),
    bias2_bfq NUMERIC(18, 6), bias2_hfq NUMERIC(18, 6), bias2_qfq NUMERIC(18, 6),
    bias3_bfq NUMERIC(18, 6), bias3_hfq NUMERIC(18, 6), bias3_qfq NUMERIC(18, 6),
    -- BOLL 布林带
    boll_upper_bfq NUMERIC(18, 6), boll_upper_hfq NUMERIC(18, 6), boll_upper_qfq NUMERIC(18, 6),
    boll_mid_bfq NUMERIC(18, 6), boll_mid_hfq NUMERIC(18, 6), boll_mid_qfq NUMERIC(18, 6),
    boll_lower_bfq NUMERIC(18, 6), boll_lower_hfq NUMERIC(18, 6), boll_lower_qfq NUMERIC(18, 6),
    -- BRAR 情绪指标
    brar_ar_bfq NUMERIC(18, 6), brar_ar_hfq NUMERIC(18, 6), brar_ar_qfq NUMERIC(18, 6),
    brar_br_bfq NUMERIC(18, 6), brar_br_hfq NUMERIC(18, 6), brar_br_qfq NUMERIC(18, 6),
    -- CCI 商品通道指数
    cci_bfq NUMERIC(18, 6), cci_hfq NUMERIC(18, 6), cci_qfq NUMERIC(18, 6),
    -- CR 能量指标
    cr_bfq NUMERIC(18, 6), cr_hfq NUMERIC(18, 6), cr_qfq NUMERIC(18, 6),
    -- DFMA 动向平均
    dfma_dif_bfq NUMERIC(18, 6), dfma_dif_hfq NUMERIC(18, 6), dfma_dif_qfq NUMERIC(18, 6),
    dfma_difma_bfq NUMERIC(18, 6), dfma_difma_hfq NUMERIC(18, 6), dfma_difma_qfq NUMERIC(18, 6),
    -- DMI 趋向指标
    dmi_adx_bfq NUMERIC(18, 6), dmi_adx_hfq NUMERIC(18, 6), dmi_adx_qfq NUMERIC(18, 6),
    dmi_adxr_bfq NUMERIC(18, 6), dmi_adxr_hfq NUMERIC(18, 6), dmi_adxr_qfq NUMERIC(18, 6),
    dmi_mdi_bfq NUMERIC(18, 6), dmi_mdi_hfq NUMERIC(18, 6), dmi_mdi_qfq NUMERIC(18, 6),
    dmi_pdi_bfq NUMERIC(18, 6), dmi_pdi_hfq NUMERIC(18, 6), dmi_pdi_qfq NUMERIC(18, 6),
    -- 涨跌天数
    downdays NUMERIC(8, 2),
    updays NUMERIC(8, 2),
    -- DPO 区间震荡线
    dpo_bfq NUMERIC(18, 6), dpo_hfq NUMERIC(18, 6), dpo_qfq NUMERIC(18, 6),
    madpo_bfq NUMERIC(18, 6), madpo_hfq NUMERIC(18, 6), madpo_qfq NUMERIC(18, 6),
    -- EMA 指数移动平均
    ema_5_bfq NUMERIC(18, 6), ema_5_hfq NUMERIC(18, 6), ema_5_qfq NUMERIC(18, 6),
    ema_10_bfq NUMERIC(18, 6), ema_10_hfq NUMERIC(18, 6), ema_10_qfq NUMERIC(18, 6),
    ema_20_bfq NUMERIC(18, 6), ema_20_hfq NUMERIC(18, 6), ema_20_qfq NUMERIC(18, 6),
    ema_30_bfq NUMERIC(18, 6), ema_30_hfq NUMERIC(18, 6), ema_30_qfq NUMERIC(18, 6),
    ema_60_bfq NUMERIC(18, 6), ema_60_hfq NUMERIC(18, 6), ema_60_qfq NUMERIC(18, 6),
    ema_90_bfq NUMERIC(18, 6), ema_90_hfq NUMERIC(18, 6), ema_90_qfq NUMERIC(18, 6),
    ema_250_bfq NUMERIC(18, 6), ema_250_hfq NUMERIC(18, 6), ema_250_qfq NUMERIC(18, 6),
    -- EMV 简易波动指标
    emv_bfq NUMERIC(18, 6), emv_hfq NUMERIC(18, 6), emv_qfq NUMERIC(18, 6),
    maemv_bfq NUMERIC(18, 6), maemv_hfq NUMERIC(18, 6), maemv_qfq NUMERIC(18, 6),
    -- EXPMA 指数平均线
    expma_12_bfq NUMERIC(18, 6), expma_12_hfq NUMERIC(18, 6), expma_12_qfq NUMERIC(18, 6),
    expma_50_bfq NUMERIC(18, 6), expma_50_hfq NUMERIC(18, 6), expma_50_qfq NUMERIC(18, 6),
    -- KDJ 随机指标
    kdj_k_bfq NUMERIC(18, 6), kdj_k_hfq NUMERIC(18, 6), kdj_k_qfq NUMERIC(18, 6),
    kdj_d_bfq NUMERIC(18, 6), kdj_d_hfq NUMERIC(18, 6), kdj_d_qfq NUMERIC(18, 6),
    kdj_j_bfq NUMERIC(18, 6), kdj_j_hfq NUMERIC(18, 6), kdj_j_qfq NUMERIC(18, 6),
    -- KTN 肯特纳通道
    ktn_down_bfq NUMERIC(18, 6), ktn_down_hfq NUMERIC(18, 6), ktn_down_qfq NUMERIC(18, 6),
    ktn_mid_bfq NUMERIC(18, 6), ktn_mid_hfq NUMERIC(18, 6), ktn_mid_qfq NUMERIC(18, 6),
    ktn_upper_bfq NUMERIC(18, 6), ktn_upper_hfq NUMERIC(18, 6), ktn_upper_qfq NUMERIC(18, 6),
    -- 极端天数
    lowdays NUMERIC(8, 2),
    topdays NUMERIC(8, 2),
    -- MA 移动平均
    ma_5_bfq NUMERIC(18, 6), ma_5_hfq NUMERIC(18, 6), ma_5_qfq NUMERIC(18, 6),
    ma_10_bfq NUMERIC(18, 6), ma_10_hfq NUMERIC(18, 6), ma_10_qfq NUMERIC(18, 6),
    ma_20_bfq NUMERIC(18, 6), ma_20_hfq NUMERIC(18, 6), ma_20_qfq NUMERIC(18, 6),
    ma_30_bfq NUMERIC(18, 6), ma_30_hfq NUMERIC(18, 6), ma_30_qfq NUMERIC(18, 6),
    ma_60_bfq NUMERIC(18, 6), ma_60_hfq NUMERIC(18, 6), ma_60_qfq NUMERIC(18, 6),
    ma_90_bfq NUMERIC(18, 6), ma_90_hfq NUMERIC(18, 6), ma_90_qfq NUMERIC(18, 6),
    ma_250_bfq NUMERIC(18, 6), ma_250_hfq NUMERIC(18, 6), ma_250_qfq NUMERIC(18, 6),
    -- MACD
    macd_dif_bfq NUMERIC(18, 6), macd_dif_hfq NUMERIC(18, 6), macd_dif_qfq NUMERIC(18, 6),
    macd_dea_bfq NUMERIC(18, 6), macd_dea_hfq NUMERIC(18, 6), macd_dea_qfq NUMERIC(18, 6),
    macd_bfq NUMERIC(18, 6), macd_hfq NUMERIC(18, 6), macd_qfq NUMERIC(18, 6),
    -- MASS 梅斯线
    mass_bfq NUMERIC(18, 6), mass_hfq NUMERIC(18, 6), mass_qfq NUMERIC(18, 6),
    ma_mass_bfq NUMERIC(18, 6), ma_mass_hfq NUMERIC(18, 6), ma_mass_qfq NUMERIC(18, 6),
    -- MFI 资金流量指标
    mfi_bfq NUMERIC(18, 6), mfi_hfq NUMERIC(18, 6), mfi_qfq NUMERIC(18, 6),
    -- MTM 动量线
    mtm_bfq NUMERIC(18, 6), mtm_hfq NUMERIC(18, 6), mtm_qfq NUMERIC(18, 6),
    mtmma_bfq NUMERIC(18, 6), mtmma_hfq NUMERIC(18, 6), mtmma_qfq NUMERIC(18, 6),
    -- OBV 能量潮
    obv_bfq NUMERIC(18, 6), obv_hfq NUMERIC(18, 6), obv_qfq NUMERIC(18, 6),
    -- PSY 心理线
    psy_bfq NUMERIC(18, 6), psy_hfq NUMERIC(18, 6), psy_qfq NUMERIC(18, 6),
    psyma_bfq NUMERIC(18, 6), psyma_hfq NUMERIC(18, 6), psyma_qfq NUMERIC(18, 6),
    -- ROC 变动率
    roc_bfq NUMERIC(18, 6), roc_hfq NUMERIC(18, 6), roc_qfq NUMERIC(18, 6),
    maroc_bfq NUMERIC(18, 6), maroc_hfq NUMERIC(18, 6), maroc_qfq NUMERIC(18, 6),
    -- RSI 相对强弱指标
    rsi_6_bfq NUMERIC(18, 6), rsi_6_hfq NUMERIC(18, 6), rsi_6_qfq NUMERIC(18, 6),
    rsi_12_bfq NUMERIC(18, 6), rsi_12_hfq NUMERIC(18, 6), rsi_12_qfq NUMERIC(18, 6),
    rsi_24_bfq NUMERIC(18, 6), rsi_24_hfq NUMERIC(18, 6), rsi_24_qfq NUMERIC(18, 6),
    -- TAQ 三均线
    taq_down_bfq NUMERIC(18, 6), taq_down_hfq NUMERIC(18, 6), taq_down_qfq NUMERIC(18, 6),
    taq_mid_bfq NUMERIC(18, 6), taq_mid_hfq NUMERIC(18, 6), taq_mid_qfq NUMERIC(18, 6),
    taq_up_bfq NUMERIC(18, 6), taq_up_hfq NUMERIC(18, 6), taq_up_qfq NUMERIC(18, 6),
    -- TRIX 三重指数平滑平均线
    trix_bfq NUMERIC(18, 6), trix_hfq NUMERIC(18, 6), trix_qfq NUMERIC(18, 6),
    trma_bfq NUMERIC(18, 6), trma_hfq NUMERIC(18, 6), trma_qfq NUMERIC(18, 6),
    -- VR 容量比率
    vr_bfq NUMERIC(18, 6), vr_hfq NUMERIC(18, 6), vr_qfq NUMERIC(18, 6),
    -- WR 威廉指标
    wr6_bfq NUMERIC(18, 6), wr6_hfq NUMERIC(18, 6), wr6_qfq NUMERIC(18, 6),
    wr10_bfq NUMERIC(18, 6), wr10_hfq NUMERIC(18, 6), wr10_qfq NUMERIC(18, 6),
    -- XSII 薛斯通道
    xsii_td1_bfq NUMERIC(18, 6), xsii_td1_hfq NUMERIC(18, 6), xsii_td1_qfq NUMERIC(18, 6),
    xsii_td2_bfq NUMERIC(18, 6), xsii_td2_hfq NUMERIC(18, 6), xsii_td2_qfq NUMERIC(18, 6),
    xsii_td3_bfq NUMERIC(18, 6), xsii_td3_hfq NUMERIC(18, 6), xsii_td3_qfq NUMERIC(18, 6),
    xsii_td4_bfq NUMERIC(18, 6), xsii_td4_hfq NUMERIC(18, 6), xsii_td4_qfq NUMERIC(18, 6),
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (ts_code, trade_date)
);
CREATE INDEX idx_stock_factor_pro_daily_ts_code ON stock_factor_pro_daily(ts_code);
CREATE INDEX idx_stock_factor_pro_daily_trade_date ON stock_factor_pro_daily(trade_date);

COMMENT ON TABLE stock_factor_pro_daily IS '股票技术因子专业版（Tushare stk_factor_pro 接口，200+指标列含三复权版本）';
COMMENT ON COLUMN stock_factor_pro_daily.asi_bfq IS 'ASI振动升降指标（不复权）';
COMMENT ON COLUMN stock_factor_pro_daily.atr_bfq IS 'ATR真实波幅（不复权）';
COMMENT ON COLUMN stock_factor_pro_daily.bbi_bfq IS 'BBI多空指数（不复权）';
COMMENT ON COLUMN stock_factor_pro_daily.bias1_bfq IS 'BIAS乖离率6日（不复权）';
COMMENT ON COLUMN stock_factor_pro_daily.boll_upper_bfq IS 'BOLL上轨（不复权）';
COMMENT ON COLUMN stock_factor_pro_daily.brar_ar_bfq IS 'BRAR情绪指标-AR（不复权）';
COMMENT ON COLUMN stock_factor_pro_daily.cci_bfq IS 'CCI商品通道指数（不复权）';
COMMENT ON COLUMN stock_factor_pro_daily.cr_bfq IS 'CR能量指标（不复权）';
COMMENT ON COLUMN stock_factor_pro_daily.dfma_dif_bfq IS 'DFMA动向平均-DIF（不复权）';
COMMENT ON COLUMN stock_factor_pro_daily.dmi_adx_bfq IS 'DMI趋向指标-ADX（不复权）';
COMMENT ON COLUMN stock_factor_pro_daily.dpo_bfq IS 'DPO区间震荡线（不复权）';
COMMENT ON COLUMN stock_factor_pro_daily.ema_5_bfq IS 'EMA指数移动平均5日（不复权）';
COMMENT ON COLUMN stock_factor_pro_daily.emv_bfq IS 'EMV简易波动指标（不复权）';
COMMENT ON COLUMN stock_factor_pro_daily.expma_12_bfq IS 'EXPMA指数平均线12日（不复权）';
COMMENT ON COLUMN stock_factor_pro_daily.kdj_k_bfq IS 'KDJ K值（不复权）';
COMMENT ON COLUMN stock_factor_pro_daily.ktn_down_bfq IS 'KTN肯特纳通道下轨（不复权）';
COMMENT ON COLUMN stock_factor_pro_daily.ma_5_bfq IS 'MA移动平均5日（不复权）';
COMMENT ON COLUMN stock_factor_pro_daily.macd_dif_bfq IS 'MACD DIF值（不复权）';
COMMENT ON COLUMN stock_factor_pro_daily.mass_bfq IS 'MASS梅斯线（不复权）';
COMMENT ON COLUMN stock_factor_pro_daily.mfi_bfq IS 'MFI资金流量指标（不复权）';
COMMENT ON COLUMN stock_factor_pro_daily.mtm_bfq IS 'MTM动量线（不复权）';
COMMENT ON COLUMN stock_factor_pro_daily.obv_bfq IS 'OBV能量潮（不复权）';
COMMENT ON COLUMN stock_factor_pro_daily.psy_bfq IS 'PSY心理线（不复权）';
COMMENT ON COLUMN stock_factor_pro_daily.roc_bfq IS 'ROC变动率（不复权）';
COMMENT ON COLUMN stock_factor_pro_daily.rsi_6_bfq IS 'RSI 6日（不复权）';
COMMENT ON COLUMN stock_factor_pro_daily.taq_down_bfq IS 'TAQ三均线下轨（不复权）';
COMMENT ON COLUMN stock_factor_pro_daily.trix_bfq IS 'TRIX三重指数平滑平均线（不复权）';
COMMENT ON COLUMN stock_factor_pro_daily.vr_bfq IS 'VR容量比率（不复权）';
COMMENT ON COLUMN stock_factor_pro_daily.wr6_bfq IS 'WR威廉指标6日（不复权）';
COMMENT ON COLUMN stock_factor_pro_daily.xsii_td1_bfq IS 'XSII薛斯通道TD1（不复权）';

-- ==================== 指数技术因子专业版 ====================

CREATE TABLE index_factor_pro_daily (
    id VARCHAR(36) PRIMARY KEY,
    ts_code VARCHAR(20) NOT NULL,
    trade_date DATE NOT NULL,
    open NUMERIC(12, 4),
    high NUMERIC(12, 4),
    low NUMERIC(12, 4),
    close NUMERIC(12, 4),
    pre_close NUMERIC(12, 4),
    change NUMERIC(12, 4),
    pct_change NUMERIC(18, 6),   -- 2026-09-19 对齐 dev：原 NUMERIC(8,4) 偏窄
    vol NUMERIC(18, 2),
    amount NUMERIC(18, 2),
    asi_bfq NUMERIC(18, 6),
    asit_bfq NUMERIC(18, 6),
    atr_bfq NUMERIC(18, 6),
    bbi_bfq NUMERIC(18, 6),
    bias1_bfq NUMERIC(18, 6),
    bias2_bfq NUMERIC(18, 6),
    bias3_bfq NUMERIC(18, 6),
    boll_lower_bfq NUMERIC(18, 6),
    boll_mid_bfq NUMERIC(18, 6),
    boll_upper_bfq NUMERIC(18, 6),
    brar_ar_bfq NUMERIC(18, 6),
    brar_br_bfq NUMERIC(18, 6),
    cci_bfq NUMERIC(18, 6),
    cr_bfq NUMERIC(18, 6),
    dfma_dif_bfq NUMERIC(18, 6),
    dfma_difma_bfq NUMERIC(18, 6),
    dmi_adx_bfq NUMERIC(18, 6),
    dmi_adxr_bfq NUMERIC(18, 6),
    dmi_mdi_bfq NUMERIC(18, 6),
    dmi_pdi_bfq NUMERIC(18, 6),
    downdays NUMERIC(12, 4),
    updays NUMERIC(12, 4),
    dpo_bfq NUMERIC(18, 6),
    madpo_bfq NUMERIC(18, 6),
    ema_bfq_10 NUMERIC(18, 6),
    ema_bfq_20 NUMERIC(18, 6),
    ema_bfq_250 NUMERIC(18, 6),
    ema_bfq_30 NUMERIC(18, 6),
    ema_bfq_5 NUMERIC(18, 6),
    ema_bfq_60 NUMERIC(18, 6),
    ema_bfq_90 NUMERIC(18, 6),
    emv_bfq NUMERIC(18, 6),
    maemv_bfq NUMERIC(18, 6),
    expma_12_bfq NUMERIC(18, 6),
    expma_50_bfq NUMERIC(18, 6),
    kdj_bfq NUMERIC(18, 6),
    kdj_d_bfq NUMERIC(18, 6),
    kdj_k_bfq NUMERIC(18, 6),
    ktn_down_bfq NUMERIC(18, 6),
    ktn_mid_bfq NUMERIC(18, 6),
    ktn_upper_bfq NUMERIC(18, 6),
    lowdays NUMERIC(12, 4),
    topdays NUMERIC(12, 4),
    ma_bfq_10 NUMERIC(18, 6),
    ma_bfq_20 NUMERIC(18, 6),
    ma_bfq_250 NUMERIC(18, 6),
    ma_bfq_30 NUMERIC(18, 6),
    ma_bfq_5 NUMERIC(18, 6),
    ma_bfq_60 NUMERIC(18, 6),
    ma_bfq_90 NUMERIC(18, 6),
    macd_bfq NUMERIC(18, 6),
    macd_dea_bfq NUMERIC(18, 6),
    macd_dif_bfq NUMERIC(18, 6),
    mass_bfq NUMERIC(18, 6),
    ma_mass_bfq NUMERIC(18, 6),
    mfi_bfq NUMERIC(18, 6),
    mtm_bfq NUMERIC(18, 6),
    mtmma_bfq NUMERIC(18, 6),
    obv_bfq NUMERIC(18, 6),
    psy_bfq NUMERIC(18, 6),
    psyma_bfq NUMERIC(18, 6),
    roc_bfq NUMERIC(18, 6),
    maroc_bfq NUMERIC(18, 6),
    rsi_bfq_12 NUMERIC(18, 6),
    rsi_bfq_24 NUMERIC(18, 6),
    rsi_bfq_6 NUMERIC(18, 6),
    taq_down_bfq NUMERIC(18, 6),
    taq_mid_bfq NUMERIC(18, 6),
    taq_up_bfq NUMERIC(18, 6),
    trix_bfq NUMERIC(18, 6),
    trma_bfq NUMERIC(18, 6),
    vr_bfq NUMERIC(18, 6),
    wr_bfq NUMERIC(18, 6),
    wr1_bfq NUMERIC(18, 6),
    xsii_td1_bfq NUMERIC(18, 6),
    xsii_td2_bfq NUMERIC(18, 6),
    xsii_td3_bfq NUMERIC(18, 6),
    xsii_td4_bfq NUMERIC(18, 6),
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (ts_code, trade_date)
);
CREATE INDEX idx_factor_pro_ts_code ON index_factor_pro_daily(ts_code);
CREATE INDEX idx_factor_pro_trade_date ON index_factor_pro_daily(trade_date);

COMMENT ON TABLE index_factor_pro_daily IS '指数技术因子专业版（Tushare idx_factor_pro 接口）';
COMMENT ON COLUMN index_factor_pro_daily.ts_code IS '指数代码（大盘指数/申万指数/中信指数）';
COMMENT ON COLUMN index_factor_pro_daily.trade_date IS '交易日期';
COMMENT ON COLUMN index_factor_pro_daily.vol IS '成交量（手）';
COMMENT ON COLUMN index_factor_pro_daily.amount IS '成交额（千元）';
COMMENT ON COLUMN index_factor_pro_daily.downdays IS '连跌天数';
COMMENT ON COLUMN index_factor_pro_daily.updays IS '连涨天数';
COMMENT ON COLUMN index_factor_pro_daily.lowdays IS '当前最低价是近多少周期内最低价的最小值';
COMMENT ON COLUMN index_factor_pro_daily.topdays IS '当前最高价是近多少周期内最高价的最大值';
-- 技术指标（均不复权_bfq，基于前复权价格计算）
COMMENT ON COLUMN index_factor_pro_daily.asi_bfq IS '振动升降指标 ASI';
COMMENT ON COLUMN index_factor_pro_daily.atr_bfq IS '真实波动N日平均值 ATR(N=20)';
COMMENT ON COLUMN index_factor_pro_daily.bbi_bfq IS 'BBI多空指标';
COMMENT ON COLUMN index_factor_pro_daily.bias1_bfq IS 'BIAS乖离率(L1=6)';
COMMENT ON COLUMN index_factor_pro_daily.boll_upper_bfq IS '布林带上轨 BOLL(N=20,P=2)';
COMMENT ON COLUMN index_factor_pro_daily.boll_mid_bfq IS '布林带中轨';
COMMENT ON COLUMN index_factor_pro_daily.boll_lower_bfq IS '布林带下轨';
COMMENT ON COLUMN index_factor_pro_daily.brar_ar_bfq IS 'BRAR情绪指标 AR';
COMMENT ON COLUMN index_factor_pro_daily.brar_br_bfq IS 'BRAR情绪指标 BR';
COMMENT ON COLUMN index_factor_pro_daily.cci_bfq IS '顺势指标 CCI(N=14)';
COMMENT ON COLUMN index_factor_pro_daily.cr_bfq IS 'CR价格动量指标(N=20)';
COMMENT ON COLUMN index_factor_pro_daily.dfma_dif_bfq IS '平行线差指标 DIF';
COMMENT ON COLUMN index_factor_pro_daily.dmi_adx_bfq IS '动向指标 ADX';
COMMENT ON COLUMN index_factor_pro_daily.dmi_pdi_bfq IS '动向指标 PDI';
COMMENT ON COLUMN index_factor_pro_daily.dmi_mdi_bfq IS '动向指标 MDI';
COMMENT ON COLUMN index_factor_pro_daily.ema_bfq_5 IS '指数移动平均 EMA(N=5)';
COMMENT ON COLUMN index_factor_pro_daily.ema_bfq_10 IS '指数移动平均 EMA(N=10)';
COMMENT ON COLUMN index_factor_pro_daily.ema_bfq_20 IS '指数移动平均 EMA(N=20)';
COMMENT ON COLUMN index_factor_pro_daily.ema_bfq_60 IS '指数移动平均 EMA(N=60)';
COMMENT ON COLUMN index_factor_pro_daily.ema_bfq_250 IS '指数移动平均 EMA(N=250)';
COMMENT ON COLUMN index_factor_pro_daily.emv_bfq IS '简易波动指标 EMV';
COMMENT ON COLUMN index_factor_pro_daily.expma_12_bfq IS 'EMA指数平均数指标(N1=12)';
COMMENT ON COLUMN index_factor_pro_daily.expma_50_bfq IS 'EMA指数平均数指标(N2=50)';
COMMENT ON COLUMN index_factor_pro_daily.kdj_k_bfq IS 'KDJ指标 K值';
COMMENT ON COLUMN index_factor_pro_daily.kdj_d_bfq IS 'KDJ指标 D值';
COMMENT ON COLUMN index_factor_pro_daily.kdj_bfq IS 'KDJ指标 J值';
COMMENT ON COLUMN index_factor_pro_daily.ktn_upper_bfq IS '肯特纳通道上轨';
COMMENT ON COLUMN index_factor_pro_daily.ktn_mid_bfq IS '肯特纳通道中轨';
COMMENT ON COLUMN index_factor_pro_daily.ktn_down_bfq IS '肯特纳通道下轨';
COMMENT ON COLUMN index_factor_pro_daily.ma_bfq_5 IS '简单移动平均 MA(N=5)';
COMMENT ON COLUMN index_factor_pro_daily.ma_bfq_10 IS '简单移动平均 MA(N=10)';
COMMENT ON COLUMN index_factor_pro_daily.ma_bfq_20 IS '简单移动平均 MA(N=20)';
COMMENT ON COLUMN index_factor_pro_daily.ma_bfq_60 IS '简单移动平均 MA(N=60)';
COMMENT ON COLUMN index_factor_pro_daily.ma_bfq_250 IS '简单移动平均 MA(N=250)';
COMMENT ON COLUMN index_factor_pro_daily.macd_dif_bfq IS 'MACD指标 DIF';
COMMENT ON COLUMN index_factor_pro_daily.macd_dea_bfq IS 'MACD指标 DEA';
COMMENT ON COLUMN index_factor_pro_daily.macd_bfq IS 'MACD指标 MACD柱';
COMMENT ON COLUMN index_factor_pro_daily.mass_bfq IS '梅斯线 MASS';
COMMENT ON COLUMN index_factor_pro_daily.mfi_bfq IS 'MFI资金流量指标(N=14)';
COMMENT ON COLUMN index_factor_pro_daily.mtm_bfq IS '动量指标 MTM(N=12)';
COMMENT ON COLUMN index_factor_pro_daily.obv_bfq IS '能量潮指标 OBV';
COMMENT ON COLUMN index_factor_pro_daily.psy_bfq IS 'PSY心理线(N=12)';
COMMENT ON COLUMN index_factor_pro_daily.roc_bfq IS '变动率指标 ROC(N=12)';
COMMENT ON COLUMN index_factor_pro_daily.rsi_bfq_6 IS 'RSI指标(N=6)';
COMMENT ON COLUMN index_factor_pro_daily.rsi_bfq_12 IS 'RSI指标(N=12)';
COMMENT ON COLUMN index_factor_pro_daily.rsi_bfq_24 IS 'RSI指标(N=24)';
COMMENT ON COLUMN index_factor_pro_daily.taq_up_bfq IS '唐安奇通道上轨(海龟交易)';
COMMENT ON COLUMN index_factor_pro_daily.taq_mid_bfq IS '唐安奇通道中轨';
COMMENT ON COLUMN index_factor_pro_daily.taq_down_bfq IS '唐安奇通道下轨';
COMMENT ON COLUMN index_factor_pro_daily.trix_bfq IS '三重指数平滑平均线 TRIX';
COMMENT ON COLUMN index_factor_pro_daily.vr_bfq IS 'VR容量比率(M1=26)';
COMMENT ON COLUMN index_factor_pro_daily.wr_bfq IS '威廉指标 W%R(N=10)';
COMMENT ON COLUMN index_factor_pro_daily.wr1_bfq IS '威廉指标 W%R(N=6)';
COMMENT ON COLUMN index_factor_pro_daily.xsii_td1_bfq IS '薛斯通道II TD1';
COMMENT ON COLUMN index_factor_pro_daily.xsii_td2_bfq IS '薛斯通道II TD2';
COMMENT ON COLUMN index_factor_pro_daily.xsii_td3_bfq IS '薛斯通道II TD3';
COMMENT ON COLUMN index_factor_pro_daily.xsii_td4_bfq IS '薛斯通道II TD4';


COMMENT ON COLUMN strategies.run_mode IS '运行模式: backtest/live/paper';
COMMENT ON COLUMN strategies.execution_mode IS '执行模式: semi_auto-半自动, full_auto-全自动';
COMMENT ON COLUMN strategy_runs.run_mode IS '运行模式: backtest/live/paper';
COMMENT ON COLUMN strategy_runs.execution_mode IS '执行模式: semi_auto-半自动, full_auto-全自动';

-- ============================================================
-- 组合实盘表（v3.5）
-- ============================================================
-- NOTE: composite_groups.strategy_ids (JSONB) 是策略→组合关系的单一数据源。
-- strategies.composite_group_id 是反向引用的冗余缓存列，由应用层维护一致性。
-- 查询"组合包含哪些策略"时，以 composite_groups.strategy_ids 为准。

-- 组合分组
CREATE TABLE IF NOT EXISTS composite_groups (
    id              VARCHAR(36) PRIMARY KEY,
    name            VARCHAR(200) NOT NULL,
    account_id      VARCHAR(36),
    strategy_ids    JSONB NOT NULL DEFAULT '[]',  -- 单一数据源: [{"strategy_id":"...","allocator_id":"..."}]
    allocator_config JSONB NOT NULL DEFAULT '{}',
    current_regime  INT DEFAULT 1,
    current_allocation JSONB,
    status          VARCHAR(20) DEFAULT 'active',
    last_rebalance_at TIMESTAMPTZ,
    created_at      TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    updated_at      TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

-- 策略表反向引用
ALTER TABLE strategies ADD COLUMN IF NOT EXISTS composite_group_id VARCHAR(36);
CREATE INDEX IF NOT EXISTS idx_strategies_composite_group ON strategies(composite_group_id);

-- 账户级每日快照（净值曲线 + 策略归因）
CREATE TABLE IF NOT EXISTS composite_account_snapshots (
    id                VARCHAR(36) PRIMARY KEY,
    composite_group_id VARCHAR(36) NOT NULL REFERENCES composite_groups(id) ON DELETE CASCADE,
    trade_date        DATE NOT NULL,
    total_nav         NUMERIC(16,4),
    daily_return      NUMERIC(10,6),
    cash              NUMERIC(16,4),
    market_value      NUMERIC(16,4),
    per_strategy      JSONB,
    regime            INT,
    allocation        JSONB,
    created_at        TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(composite_group_id, trade_date)
);

-- 迁移 2026-08（C14）：signals 数据资产闭环列（现有库执行）
-- ALTER TABLE signals ADD COLUMN IF NOT EXISTS is_executed BOOLEAN DEFAULT false;
-- ALTER TABLE signals ADD COLUMN IF NOT EXISTS pnl_outcome NUMERIC(10,4);

-- 阶段4b（2026-08）：恐慌指数表（恐慌抄底策略触发判据，日频，普通表）
CREATE TABLE IF NOT EXISTS panic_index (
    trade_date      DATE NOT NULL,
    panic_idx       NUMERIC(8,4) NOT NULL,   -- 恐慌指数 = |全市场跌幅中位数| × 下跌比例
    median_pct_chg  NUMERIC(8,4),            -- 当日全市场涨跌幅中位数（%）
    down_ratio      NUMERIC(8,4),            -- 下跌家数 / 总家数
    created_at      TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (trade_date)
);
CREATE INDEX IF NOT EXISTS idx_panic_index_date ON panic_index(trade_date);
COMMENT ON TABLE panic_index IS '恐慌指数（阶段4b）：全市场恐慌程度日频指标，恐慌抄底策略触发判据';
COMMENT ON COLUMN panic_index.panic_idx IS '恐慌指数 = |跌幅中位数(%)| × 下跌比例；>=3.0 为触发阈值（M2 反例统计修订）';



-- ============================================================
-- 第七部分：对齐现有库（dev）  —— 2026-09-19
-- ============================================================
-- 背景：本脚本与实际运行的 `quant_signals_dev` 存在三类差异，
--       会让「按本脚本重建生产库」**静默丢数据**。此处**以 dev 为准**收敛：
--
--   · dev 有、本脚本缺的 **24 个列**（`signals.is_executed` /
--     `signals.pnl_outcome` / `market_state_daily.above_ma250_pct` /
--     `stock_expresses.*` 21 列）→ 补齐
--   · dev 有、本脚本缺的表 `margin`（8,856 行）→ 补齐
--   · dev 有的 **21 个非约束索引** → 补齐
--
--   另有**已就地修正**的差异（见文件内各处注释）：
--     `sys_users.password` VARCHAR(100→500)、`stock_daily.pct_chg`
--     NUMERIC(10,4→18,6)、`signals.{price_limit_low,price_limit_high,
--     max_slippage_pct}` NUMERIC→DOUBLE PRECISION、
--     `*_factor_pro_daily` 六列 NUMERIC(8,4→18,6)、
--     以及 `stock_daily` / `stock_adj_factor` / `trade_calendar`
--     三张表的**超表声明移除**（dev 中均为普通表）。
--
-- ⚠️ 已排除：`signals_backup_20260825`（mock 数据污染的备份表，**待 DROP**，
--    不应建进新库）。
-- ============================================================

-- ---------- A. 补 dev 有、DDL 无的列 ----------
ALTER TABLE market_state_daily ADD COLUMN IF NOT EXISTS above_ma250_pct NUMERIC(6,3);
ALTER TABLE signals ADD COLUMN IF NOT EXISTS is_executed BOOLEAN DEFAULT false;
ALTER TABLE signals ADD COLUMN IF NOT EXISTS pnl_outcome NUMERIC(10,4);
ALTER TABLE stock_expresses ADD COLUMN IF NOT EXISTS diluted_roe NUMERIC(12,4);
ALTER TABLE stock_expresses ADD COLUMN IF NOT EXISTS bps NUMERIC(18,4);
ALTER TABLE stock_expresses ADD COLUMN IF NOT EXISTS eps_last_year NUMERIC(18,4);
ALTER TABLE stock_expresses ADD COLUMN IF NOT EXISTS growth_assets NUMERIC(18,4);
ALTER TABLE stock_expresses ADD COLUMN IF NOT EXISTS growth_bps NUMERIC(18,4);
ALTER TABLE stock_expresses ADD COLUMN IF NOT EXISTS is_audit INTEGER;
ALTER TABLE stock_expresses ADD COLUMN IF NOT EXISTS np_last_year NUMERIC(18,4);
ALTER TABLE stock_expresses ADD COLUMN IF NOT EXISTS op_last_year NUMERIC(18,4);
ALTER TABLE stock_expresses ADD COLUMN IF NOT EXISTS open_bps NUMERIC(18,4);
ALTER TABLE stock_expresses ADD COLUMN IF NOT EXISTS open_net_assets NUMERIC(18,4);
ALTER TABLE stock_expresses ADD COLUMN IF NOT EXISTS or_last_year NUMERIC(18,4);
ALTER TABLE stock_expresses ADD COLUMN IF NOT EXISTS perf_summary TEXT;
ALTER TABLE stock_expresses ADD COLUMN IF NOT EXISTS remark TEXT;
ALTER TABLE stock_expresses ADD COLUMN IF NOT EXISTS tp_last_year NUMERIC(18,4);
ALTER TABLE stock_expresses ADD COLUMN IF NOT EXISTS update_flag VARCHAR(10);
ALTER TABLE stock_expresses ADD COLUMN IF NOT EXISTS yoy_dedu_np NUMERIC(18,4);
ALTER TABLE stock_expresses ADD COLUMN IF NOT EXISTS yoy_equity NUMERIC(18,4);
ALTER TABLE stock_expresses ADD COLUMN IF NOT EXISTS yoy_op NUMERIC(18,4);
ALTER TABLE stock_expresses ADD COLUMN IF NOT EXISTS yoy_roe NUMERIC(18,4);
ALTER TABLE stock_expresses ADD COLUMN IF NOT EXISTS yoy_sales NUMERIC(18,4);
ALTER TABLE stock_expresses ADD COLUMN IF NOT EXISTS yoy_tp NUMERIC(18,4);
--  （共 24 列）

-- ---------- B. 补表 margin ----------
CREATE TABLE IF NOT EXISTS margin (
    id SERIAL,
    trade_date DATE NOT NULL,
    exchange_id VARCHAR(10),
    rzye NUMERIC,
    rzmre NUMERIC,
    rzche NUMERIC,
    rqye NUMERIC,
    rqmcl NUMERIC,
    rzrqye NUMERIC,
    rqyl NUMERIC,
    created_at TIMESTAMPTZ DEFAULT now()
);
ALTER TABLE margin
    ADD PRIMARY KEY (id),
    ADD UNIQUE (trade_date, exchange_id);

-- ---------- C. 补 dev 有的非约束索引 ----------
CREATE INDEX IF NOT EXISTS idx_scenarios_discarded ON public.backtest_scenarios USING btree (discarded_at, status) WHERE ((status)::text = 'discarded'::text);
CREATE INDEX IF NOT EXISTS idx_scenarios_status ON public.backtest_scenarios USING btree (status, created_at);
CREATE INDEX IF NOT EXISTS idx_backtest_tasks_version ON public.backtest_tasks USING btree (strategy_version_id) WHERE (strategy_version_id IS NOT NULL);
CREATE INDEX IF NOT EXISTS idx_sync_tasks_created ON public.data_sync_tasks USING btree (created_at DESC);
CREATE INDEX IF NOT EXISTS idx_sync_tasks_parent ON public.data_sync_tasks USING btree (parent_task_id);
CREATE INDEX IF NOT EXISTS idx_sync_tasks_status_end_time ON public.data_sync_tasks USING btree (status, end_time);
CREATE INDEX IF NOT EXISTS idx_sync_tasks_user_created ON public.data_sync_tasks USING btree (user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_sync_tasks_user_status ON public.data_sync_tasks USING btree (user_id, status);
CREATE INDEX IF NOT EXISTS idx_factor_lookup ON public.factor_data USING btree (ts_code, factor_code, trade_date DESC);
CREATE INDEX IF NOT EXISTS idx_factor_research_research_id ON public.factor_research USING btree (research_id);
CREATE INDEX IF NOT EXISTS market_state_daily_trade_date_idx ON public.market_state_daily USING btree (trade_date DESC);
CREATE INDEX IF NOT EXISTS idx_signals_version ON public.signals USING btree (strategy_version_id, signal_time DESC) WHERE (strategy_version_id IS NOT NULL);
CREATE INDEX IF NOT EXISTS idx_adjusted_prices_date ON public.stock_adjusted_prices USING btree (trade_date DESC);
CREATE INDEX IF NOT EXISTS idx_adjusted_prices_ts_code ON public.stock_adjusted_prices USING btree (ts_code);
CREATE UNIQUE INDEX IF NOT EXISTS uq_adjusted_prices_code_date ON public.stock_adjusted_prices USING btree (ts_code, trade_date);
CREATE INDEX IF NOT EXISTS stock_minutes_trade_time_idx ON public.stock_minutes USING btree (trade_time DESC);
CREATE INDEX IF NOT EXISTS idx_sdp_run_id ON public.strategy_daily_performance USING btree (strategy_run_id);
CREATE INDEX IF NOT EXISTS idx_strategy_runs_version ON public.strategy_runs USING btree (strategy_version_id) WHERE (strategy_version_id IS NOT NULL);
CREATE INDEX IF NOT EXISTS idx_trade_calendar_cal_date ON public.trade_calendar USING btree (cal_date);
CREATE INDEX IF NOT EXISTS idx_trade_calendar_is_open ON public.trade_calendar USING btree (is_open);
CREATE INDEX IF NOT EXISTS idx_trade_calendar_pretrade ON public.trade_calendar USING btree (pretrade_date);
--  （共 21 条）

-- 汇总：列 24 / 表 1 / 索引 21




-- ============================================================
-- 第八部分：外键对齐现有库（dev）  —— 2026-09-19
-- ============================================================
-- 背景：本脚本与现有库（dev）在外键上曾有 14 处差异（dev 88 / 本脚本 82）。
--       其中 5 处已就地修正（见文件内注释）：
--         · `sys_user_roles.user_id` / `user_preferences.user_id` 去掉 `ON DELETE CASCADE`
--         · `strategy_templates.source_template_id` 去掉自引用 FK
--         · `strategy_versions.strategy_id` 约束名 → `strategy_versions_strategy_id_fkey`
--         · `signals.strategy_version_id` 约束名 → `fk_signals_version`
--       以下 **7 个外键本脚本原先完全没有**（dev 有），在此补齐。
--       约束名一律沿用 dev，便于两库逐项对账。
-- ============================================================

ALTER TABLE backtest_scenarios
    ADD CONSTRAINT fk_scenario_source_strategy
    FOREIGN KEY (source_strategy_id) REFERENCES strategies(id) ON DELETE SET NULL;

ALTER TABLE backtest_scenarios
    ADD CONSTRAINT fk_scenario_template
    FOREIGN KEY (template_id) REFERENCES strategy_templates(id) ON DELETE SET NULL;

ALTER TABLE backtest_tasks
    ADD CONSTRAINT fk_backtest_tasks_scenario
    FOREIGN KEY (scenario_id) REFERENCES backtest_scenarios(id) ON DELETE SET NULL;

ALTER TABLE backtest_tasks
    ADD CONSTRAINT fk_backtest_tasks_version
    FOREIGN KEY (strategy_version_id) REFERENCES strategy_versions(id) ON DELETE SET NULL;

-- `etf_daily` 是超表；本外键指向 `etf_basic(ts_code)` —— 装载顺序上 `etf_basic` 必须先行。
ALTER TABLE etf_daily
    ADD CONSTRAINT etf_daily_ts_code_fkey
    FOREIGN KEY (ts_code) REFERENCES etf_basic(ts_code);

ALTER TABLE signals
    ADD CONSTRAINT signals_reviewed_by_fkey
    FOREIGN KEY (reviewed_by) REFERENCES sys_users(id);

-- ⚠️ 本外键与 `backtest_scenarios.source_strategy_id` **互相引用**（循环），
--    故必须放在两个表都建好之后（此处）。
ALTER TABLE strategies
    ADD CONSTRAINT fk_strategy_promoted_from
    FOREIGN KEY (promoted_from_scenario_id) REFERENCES backtest_scenarios(id) ON DELETE SET NULL;


-- ============================================================
-- 2026-11-08 日频数据底座（REQ-20261108-daily-data-base）
-- ------------------------------------------------------------
-- 56 张数据表 + 1 张回填进度表。字段以 2026-11-08 实调探针为准
-- （docs/09-交付记录/REQ-20261108-daily-data-base/assets/api_probe.md）。
-- 通用列：data_source / fetched_at / created_at / updated_at。
-- 业务列也叫 source 的表（macro_rate、stock_moneyflow_*、market_daily_info），
-- 其 source 表示口径（dc/ths/sse/szse），通用列仍用 data_source。
-- 单位：金额=元；量=股/手/张（各表注释写明）；价格 NUMERIC(12,4)/(14,4)；
--       汇率 NUMERIC(18,6)；比率 NUMERIC(12,6)。
-- 幂等：应用脚本只执行本标记段内的语句，且全部 CREATE TABLE IF NOT EXISTS。
-- ============================================================

-- ===== BEGIN DAILY_DATA_BASE =====

-- ---------- P0b 外汇 / 基金 ----------

CREATE TABLE IF NOT EXISTS fx_basic (
    ts_code           VARCHAR(20) PRIMARY KEY,  -- 代码
    name              VARCHAR(80),  -- 名称
    classify          VARCHAR(40),  -- 分类
    exchange          VARCHAR(20),  -- 交易所
    min_unit          NUMERIC(18,6),  -- 最小交易单位
    max_unit          NUMERIC(18,6),  -- 最大交易单位
    pip               NUMERIC(10,6),  -- 点值
    pip_cost          NUMERIC(18,6),  -- 点差成本
    target_spread     NUMERIC(18,6),      -- 源字段拼写为 traget_spread，入库改名
    min_stop_distance NUMERIC(18,6),  -- 最小止损距离
    trading_hours     VARCHAR(100),  -- 交易时段
    break_time        VARCHAR(100),  -- 休市时间
    data_source       VARCHAR(16) NOT NULL DEFAULT 'tushare',  -- 数据来源
    fetched_at        TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 抓取时间
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 创建时间
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT now()  -- 更新时间
);
COMMENT ON TABLE fx_basic IS '外汇基础信息（Tushare fx_obasic）；traget_spread 已改名 target_spread';

CREATE TABLE IF NOT EXISTS fx_daily (
    ts_code     VARCHAR(20) NOT NULL,  -- 代码
    trade_date  DATE        NOT NULL,     -- 北京业务日 = 源 GMT 日期 + 1 天
    source_date DATE,                     -- 源 GMT 日期，保留便于回溯
    bid_open    NUMERIC(18,6),  -- 买报价开盘价
    bid_close   NUMERIC(18,6),  -- 买报价收盘价
    bid_high    NUMERIC(18,6),  -- 买报价最高价
    bid_low     NUMERIC(18,6),  -- 买报价最低价
    ask_open    NUMERIC(18,6),  -- 卖报价开盘价
    ask_close   NUMERIC(18,6),  -- 卖报价收盘价
    ask_high    NUMERIC(18,6),  -- 卖报价最高价
    ask_low     NUMERIC(18,6),  -- 卖报价最低价
    tick_qty    BIGINT,  -- 最小变动量
    data_source VARCHAR(16) NOT NULL DEFAULT 'tushare',  -- 数据来源
    fetched_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 抓取时间
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 创建时间
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 更新时间
    PRIMARY KEY (ts_code, trade_date)
);
COMMENT ON TABLE fx_daily IS '外汇日线（Tushare fx_daily）；trade_date 已转北京业务日；源不返回 exchange';

CREATE TABLE IF NOT EXISTS fund_nav (
    ts_code        VARCHAR(20) NOT NULL,  -- 代码
    nav_date       DATE        NOT NULL,  -- 净值日期
    ann_date       DATE,  -- 公告日期
    unit_nav       NUMERIC(18,6),  -- 单位净值
    accum_nav      NUMERIC(18,6),  -- 累计净值
    accum_div      NUMERIC(18,6),  -- 累计分红
    net_asset      NUMERIC(20,2),  -- 资产净值
    adj_nav        NUMERIC(18,6),  -- 复权净值
    update_flag    VARCHAR(8),  -- 净值更新标志
    data_source    VARCHAR(16) NOT NULL DEFAULT 'tushare',  -- 数据来源
    fetched_at     TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 抓取时间
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 创建时间
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 更新时间
    PRIMARY KEY (ts_code, nav_date)
);
CREATE INDEX IF NOT EXISTS idx_fund_nav_ann ON fund_nav(ann_date);
COMMENT ON TABLE fund_nav IS '基金净值（Tushare fund_nav）；PIT 用 ann_date，QDII 净值常滞后 1-2 个交易日';

CREATE TABLE IF NOT EXISTS fund_basic (
    ts_code        VARCHAR(20) PRIMARY KEY,  -- 代码
    name           VARCHAR(80),  -- 名称
    management     VARCHAR(80),  -- 基金管理人
    custodian      VARCHAR(80),  -- 托管人
    fund_type      VARCHAR(40),  -- 基金类型
    found_date     DATE,  -- 成立日
    due_date       DATE,  -- 到期日
    list_date      DATE,  -- 上市日
    issue_date     DATE,  -- 发行日
    delist_date    DATE,  -- 退市日
    issue_amount   NUMERIC(20,4),  -- 发行量
    m_fee          NUMERIC(10,4),  -- 管理费率
    c_fee          NUMERIC(10,4),  -- 托管费率
    duration_year  NUMERIC(10,4),  -- 存续年限
    p_value        NUMERIC(12,4),  -- 面值
    min_amount     NUMERIC(20,4),  -- 最小申购金额
    exp_return     NUMERIC(12,4),  -- 预期收益率
    benchmark      TEXT,  -- 业绩比较基准
    status         VARCHAR(8),  -- 上市状态
    invest_type    VARCHAR(40),  -- 投资类型
    type           VARCHAR(20),  -- 基金类型代码
    trustee        VARCHAR(80),  -- 受托人
    purc_startdate DATE,  -- 申购起始日
    redm_startdate DATE,  -- 赎回起始日
    market         VARCHAR(8),  -- 市场
    data_source    VARCHAR(16) NOT NULL DEFAULT 'tushare',  -- 数据来源
    fetched_at     TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 抓取时间
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 创建时间
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT now()  -- 更新时间
);
COMMENT ON TABLE fund_basic IS '基金基础信息（Tushare fund_basic）';

CREATE TABLE IF NOT EXISTS fund_company (
    name           VARCHAR(80) PRIMARY KEY,  -- 名称
    shortname      VARCHAR(80),  -- 简称
    province       VARCHAR(40),  -- 省份
    city           VARCHAR(40),  -- 城市
    address        VARCHAR(200),  -- 注册地址
    phone          VARCHAR(80),  -- 联系电话
    office         VARCHAR(200),  -- 办公地址
    website        VARCHAR(120),  -- 网址
    chairman       VARCHAR(40),  -- 董事长
    manager        VARCHAR(40),  -- 总经理/基金经理
    reg_capital    NUMERIC(20,4),  -- 注册资本
    setup_date     DATE,  -- 成立日期
    end_date       DATE,  -- 结束日
    employees      INTEGER,  -- 员工人数
    main_business  TEXT,  -- 主营业务
    org_code       VARCHAR(40),  -- 组织机构代码
    credit_code    VARCHAR(40),  -- 统一社会信用代码
    data_source    VARCHAR(16) NOT NULL DEFAULT 'tushare',  -- 数据来源
    fetched_at     TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 抓取时间
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 创建时间
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT now()  -- 更新时间
);
COMMENT ON TABLE fund_company IS '基金公司（Tushare fund_company）';

CREATE TABLE IF NOT EXISTS fund_manager (
    ts_code      VARCHAR(20) NOT NULL,  -- 代码
    ann_date     DATE        NOT NULL DEFAULT DATE '1900-01-01',  -- 公告日期
    name         VARCHAR(40) NOT NULL,  -- 名称
    gender       VARCHAR(8),  -- 性别
    birth_year   VARCHAR(8),  -- 出生年份
    edu          VARCHAR(40),  -- 学历
    nationality  VARCHAR(40),  -- 国籍
    begin_date   DATE        NOT NULL DEFAULT DATE '1900-01-01',  -- 任职起始日
    end_date     DATE,  -- 结束日
    resume       TEXT,  -- 个人简历
    data_source  VARCHAR(16) NOT NULL DEFAULT 'tushare',  -- 数据来源
    fetched_at   TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 抓取时间
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 创建时间
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 更新时间
    PRIMARY KEY (ts_code, ann_date, name, begin_date)
);
COMMENT ON TABLE fund_manager IS '基金经理（Tushare fund_manager）；空公告/任职日以 1900-01-01 占位以保幂等';

CREATE TABLE IF NOT EXISTS fund_div (
    ts_code       VARCHAR(20) NOT NULL,  -- 代码
    ann_date      DATE        NOT NULL DEFAULT DATE '1900-01-01',  -- 公告日期
    imp_anndate   DATE,  -- 分红实施公告日
    base_date     DATE,  -- 基准日
    div_proc      VARCHAR(40) NOT NULL DEFAULT '',  -- 分红进度
    record_date   DATE,  -- 权益登记日
    ex_date       DATE,  -- 除息日
    pay_date      DATE,  -- 派息日
    earpay_date   DATE,  -- 收益支付日
    net_ex_date   DATE,  -- 净值除息日
    div_cash      NUMERIC(18,6),  -- 每份分红金额
    base_unit     NUMERIC(18,6),  -- 基准份额
    ear_distr     NUMERIC(18,6),  -- 收益分配
    ear_amount    NUMERIC(20,2),  -- 收益金额
    account_date  DATE,  -- 权益登记日
    base_year     VARCHAR(8),  -- 基准年份
    data_source   VARCHAR(16) NOT NULL DEFAULT 'tushare',  -- 数据来源
    fetched_at    TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 抓取时间
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 创建时间
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 更新时间
    PRIMARY KEY (ts_code, ann_date, div_proc)
);
COMMENT ON TABLE fund_div IS '基金分红（Tushare fund_div）；主键用 ann_date 而非 ex_date（后者可空）';

CREATE TABLE IF NOT EXISTS fund_share (
    ts_code      VARCHAR(20) NOT NULL,  -- 代码
    trade_date   DATE        NOT NULL,  -- 交易日期
    fd_share     NUMERIC(20,4),  -- 基金份额
    fund_type    VARCHAR(40),  -- 基金类型
    market       VARCHAR(8),  -- 市场
    data_source  VARCHAR(16) NOT NULL DEFAULT 'tushare',  -- 数据来源
    fetched_at   TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 抓取时间
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 创建时间
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 更新时间
    PRIMARY KEY (ts_code, trade_date)
);
COMMENT ON TABLE fund_share IS '基金份额（Tushare fund_share）；fd_share 单位=万份';

CREATE TABLE IF NOT EXISTS fund_daily_ex (
    ts_code      VARCHAR(20) NOT NULL,  -- 代码
    trade_date   DATE        NOT NULL,  -- 交易日期
    pre_close    NUMERIC(12,4),  -- 前收盘价
    open         NUMERIC(12,4),  -- 开盘价
    high         NUMERIC(12,4),  -- 最高价
    low          NUMERIC(12,4),  -- 最低价
    close        NUMERIC(12,4),  -- 收盘价
    change       NUMERIC(12,4),  -- 涨跌额
    pct_chg      NUMERIC(10,4),  -- 涨跌幅（%）
    vol          NUMERIC(20,4),  -- 成交量
    amount       NUMERIC(20,2),  -- 成交额
    data_source  VARCHAR(16) NOT NULL DEFAULT 'tushare',  -- 数据来源
    fetched_at   TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 抓取时间
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 创建时间
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 更新时间
    PRIMARY KEY (ts_code, trade_date)
);
COMMENT ON TABLE fund_daily_ex IS '非 ETF 基金日线（Tushare fund_daily）；ETF 部分仍由 etf_daily 承载';

-- ---------- P0b 两融 / 改名 / 新股 / 指数月线 / 宏观 ----------

CREATE TABLE IF NOT EXISTS stock_margin_detail (
    trade_date DATE        NOT NULL,  -- 交易日期
    ts_code    VARCHAR(12) NOT NULL,  -- 代码
    rzye       NUMERIC(20,2),  -- 融资余额
    rqye       NUMERIC(20,2),  -- 融券余额
    rzmre      NUMERIC(20,2),  -- 融资买入额
    rqyl       NUMERIC(20,2),  -- 融券余量
    rzche      NUMERIC(20,2),  -- 融资偿还额
    rqchl      NUMERIC(20,2),  -- 融券偿还量
    rqmcl      NUMERIC(20,2),  -- 融券卖出量
    rzrqye     NUMERIC(20,2),  -- 融资融券余额
    data_source VARCHAR(16) NOT NULL DEFAULT 'tushare',  -- 数据来源
    fetched_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 抓取时间
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 创建时间
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 更新时间
    PRIMARY KEY (trade_date, ts_code)
);
COMMENT ON TABLE stock_margin_detail IS '个股两融明细（Tushare margin_detail）；源不返回 name；T 日晚发布';

CREATE TABLE IF NOT EXISTS stock_margin_secs (
    trade_date DATE        NOT NULL,  -- 交易日期
    ts_code    VARCHAR(12) NOT NULL,  -- 代码
    name       VARCHAR(40),  -- 名称
    exchange   VARCHAR(10),  -- 交易所
    data_source VARCHAR(16) NOT NULL DEFAULT 'tushare',  -- 数据来源
    fetched_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 抓取时间
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 创建时间
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 更新时间
    PRIMARY KEY (trade_date, ts_code)
);
COMMENT ON TABLE stock_margin_secs IS '两融标的名单（Tushare margin_secs，盘前）';

CREATE TABLE IF NOT EXISTS stock_namechange (
    ts_code       VARCHAR(12) NOT NULL,  -- 代码
    start_date    DATE        NOT NULL,  -- 起始日
    name          VARCHAR(40) NOT NULL,  -- 名称
    end_date      DATE,  -- 结束日
    ann_date      DATE,  -- 公告日期
    change_reason VARCHAR(200),  -- 变更原因
    is_st         BOOLEAN,  -- 是否ST
    data_source   VARCHAR(16) NOT NULL DEFAULT 'tushare',  -- 数据来源
    fetched_at    TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 抓取时间
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 创建时间
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 更新时间
    PRIMARY KEY (ts_code, start_date, name)
);
CREATE INDEX IF NOT EXISTS idx_namechange_ann ON stock_namechange(ann_date);
COMMENT ON TABLE stock_namechange IS '股票曾用名全量（Tushare namechange）；is_st 由 name 派生';

CREATE TABLE IF NOT EXISTS stock_new_share (
    ts_code       VARCHAR(12) PRIMARY KEY,  -- 代码
    sub_code      VARCHAR(20),  -- 申购代码
    name          VARCHAR(40),  -- 名称
    ipo_date      DATE,  -- 上市日
    issue_date    DATE,  -- 发行日
    amount        NUMERIC(20,4),  -- 成交额
    market_amount NUMERIC(20,4),  -- 上网发行量
    price         NUMERIC(12,4),  -- 成交价
    pe            NUMERIC(12,4),  -- 市盈率
    limit_amount  NUMERIC(20,4),  -- 申购上限
    funds         NUMERIC(20,2),  -- 募集资金
    ballot        NUMERIC(12,6),  -- 中签率
    data_source   VARCHAR(16) NOT NULL DEFAULT 'tushare',  -- 数据来源
    fetched_at    TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 抓取时间
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 创建时间
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now()  -- 更新时间
);
COMMENT ON TABLE stock_new_share IS 'IPO 新股（Tushare new_share）；amount/market_amount 单位=万股';

CREATE TABLE IF NOT EXISTS index_monthly (
    ts_code    VARCHAR(20) NOT NULL,  -- 代码
    trade_date DATE        NOT NULL,  -- 交易日期
    close      NUMERIC(14,4),  -- 收盘价
    open       NUMERIC(14,4),  -- 开盘价
    high       NUMERIC(14,4),  -- 最高价
    low        NUMERIC(14,4),  -- 最低价
    pre_close  NUMERIC(14,4),  -- 前收盘价
    change     NUMERIC(14,4),  -- 涨跌额
    pct_chg    NUMERIC(10,4),  -- 涨跌幅（%）
    vol        NUMERIC(20,2),  -- 成交量
    amount     NUMERIC(20,2),  -- 成交额
    data_source VARCHAR(16) NOT NULL DEFAULT 'tushare',  -- 数据来源
    fetched_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 抓取时间
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 创建时间
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 更新时间
    PRIMARY KEY (ts_code, trade_date)
);
COMMENT ON TABLE index_monthly IS '指数月线（Tushare index_monthly）';

CREATE TABLE IF NOT EXISTS macro_rate (
    trade_date DATE        NOT NULL,  -- 交易日期
    source     VARCHAR(16) NOT NULL,   -- 来源/口径；shibor/libor/hibor/us_tbr/us_tycr
    currency   VARCHAR(8)  NOT NULL,   -- CNY/USD/HKD（libor 取源 curr_type）
    tenor      VARCHAR(8)  NOT NULL,   -- 期限；ON/1W/1M/3M/1Y/W4_BD/M1/Y10 ...
    value      NUMERIC(12,6),  -- 利率值
    data_source VARCHAR(16) NOT NULL DEFAULT 'tushare',  -- 数据来源
    fetched_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 抓取时间
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 创建时间
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 更新时间
    PRIMARY KEY (trade_date, source, currency, tenor)
);
COMMENT ON TABLE macro_rate IS '利率长表（Tushare shibor/libor/hibor/us_tbr/us_tycr）；宽表按期限拆行';

CREATE TABLE IF NOT EXISTS macro_sf (
    month       VARCHAR(8) PRIMARY KEY,  -- 月份
    inc_month   NUMERIC(20,4),  -- 当月增量
    inc_cumval  NUMERIC(20,4),  -- 累计增量
    stk_endval  NUMERIC(20,4),  -- 期末存量
    data_source VARCHAR(16) NOT NULL DEFAULT 'tushare',  -- 数据来源
    fetched_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 抓取时间
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 创建时间
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()  -- 更新时间
);
COMMENT ON TABLE macro_sf IS '社融（Tushare sf_month）；单位=亿元';

CREATE TABLE IF NOT EXISTS macro_money (
    month       VARCHAR(8) PRIMARY KEY,  -- 月份
    m0          NUMERIC(20,4), m0_yoy NUMERIC(10,4), m0_mom NUMERIC(10,4),  -- M0（流通中现金）
    m1          NUMERIC(20,4), m1_yoy NUMERIC(10,4), m1_mom NUMERIC(10,4),  -- M1（狭义货币）
    m2          NUMERIC(20,4), m2_yoy NUMERIC(10,4), m2_mom NUMERIC(10,4),  -- M2（广义货币）
    data_source VARCHAR(16) NOT NULL DEFAULT 'tushare',  -- 数据来源
    fetched_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 抓取时间
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 创建时间
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()  -- 更新时间
);
COMMENT ON TABLE macro_money IS '货币供应（Tushare cn_m）；M0/M1/M2 单位=亿元';

CREATE TABLE IF NOT EXISTS macro_pmi (
    month       VARCHAR(8) PRIMARY KEY,  -- 月份
    pmi010000   NUMERIC(10,4),  -- 制造业PMI
    pmi010100   NUMERIC(10,4),  -- 制造业生产
    pmi010200   NUMERIC(10,4),  -- 制造业新订单
    pmi010300   NUMERIC(10,4),  -- 制造业原材料库存
    pmi020100   NUMERIC(10,4),  -- 非制造业商务活动
    pmi030000   NUMERIC(10,4),  -- 综合PMI
    raw         JSONB,  -- 原始JSON
    data_source VARCHAR(16) NOT NULL DEFAULT 'tushare',  -- 数据来源
    fetched_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 抓取时间
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 创建时间
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()  -- 更新时间
);
COMMENT ON TABLE macro_pmi IS 'PMI（Tushare cn_pmi）；常用分项独立列，其余 50+ 分项进 raw JSONB';

-- ---------- P0c 龙虎榜 / 筹码 / THS / 资金流 / 市场统计 ----------

CREATE TABLE IF NOT EXISTS stock_top_list (
    id            BIGSERIAL PRIMARY KEY,  -- 自增主键
    trade_date    DATE        NOT NULL,  -- 交易日期
    ts_code       VARCHAR(12) NOT NULL,  -- 代码
    name          VARCHAR(40),  -- 名称
    close         NUMERIC(12,4),  -- 收盘价
    pct_change    NUMERIC(10,4),  -- 涨跌幅（%）
    turnover_rate NUMERIC(10,4),  -- 换手率（%）
    amount        NUMERIC(20,2),  -- 成交额
    l_sell        NUMERIC(20,2),  -- 龙虎榜卖出额
    l_buy         NUMERIC(20,2),  -- 龙虎榜买入额
    l_amount      NUMERIC(20,2),  -- 龙虎榜成交额
    net_amount    NUMERIC(20,2),  -- 净额
    net_rate      NUMERIC(12,6),  -- 净额占比
    amount_rate   NUMERIC(12,6),  -- 成交额占比
    float_values  NUMERIC(20,2),  -- 流通市值
    reason        VARCHAR(200) NOT NULL DEFAULT '',  -- 上榜原因
    data_source   VARCHAR(16) NOT NULL DEFAULT 'tushare',  -- 数据来源
    fetched_at    TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 抓取时间
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 创建时间
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 更新时间
    UNIQUE (trade_date, ts_code, reason)
);
COMMENT ON TABLE stock_top_list IS '龙虎榜每日统计（Tushare top_list）；T 日晚发布';

CREATE TABLE IF NOT EXISTS stock_top_inst (
    id          BIGSERIAL PRIMARY KEY,  -- 自增主键
    trade_date  DATE        NOT NULL,  -- 交易日期
    ts_code     VARCHAR(12) NOT NULL,  -- 代码
    exalter     VARCHAR(200) NOT NULL,  -- 营业部/机构名称
    buy         NUMERIC(20,2),  -- 买入额
    buy_rate    NUMERIC(12,6),  -- 买入占比
    sell        NUMERIC(20,2),  -- 卖出额
    sell_rate   NUMERIC(12,6),  -- 卖出占比
    net_buy     NUMERIC(20,2),  -- 净买入额
    side        CHAR(1)     NOT NULL DEFAULT '',  -- 买卖方向（0买方/1卖方）
    reason      VARCHAR(200) NOT NULL DEFAULT '',  -- 上榜原因
    data_source VARCHAR(16) NOT NULL DEFAULT 'tushare',  -- 数据来源
    fetched_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 抓取时间
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 创建时间
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 更新时间
    UNIQUE (trade_date, ts_code, exalter, side, reason)
);
COMMENT ON TABLE stock_top_inst IS '龙虎榜机构交易（Tushare top_inst）；side 0=买方 1=卖方';

CREATE TABLE IF NOT EXISTS stock_cyq_perf (
    ts_code     VARCHAR(12) NOT NULL,  -- 代码
    trade_date  DATE        NOT NULL,  -- 交易日期
    his_low     NUMERIC(12,4),  -- 历史最低价
    his_high    NUMERIC(12,4),  -- 历史最高价
    cost_5pct   NUMERIC(12,4),  -- 5%成本分位
    cost_15pct  NUMERIC(12,4),  -- 15%成本分位
    cost_50pct  NUMERIC(12,4),  -- 50%成本分位
    cost_85pct  NUMERIC(12,4),  -- 85%成本分位
    cost_95pct  NUMERIC(12,4),  -- 95%成本分位
    weight_avg  NUMERIC(12,4),  -- 加权平均成本
    winner_rate NUMERIC(12,6),  -- 获利比例
    data_source VARCHAR(16) NOT NULL DEFAULT 'tushare',  -- 数据来源
    fetched_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 抓取时间
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 创建时间
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 更新时间
    PRIMARY KEY (ts_code, trade_date)
);
COMMENT ON TABLE stock_cyq_perf IS '每日筹码及胜率（Tushare cyq_perf）';

CREATE TABLE IF NOT EXISTS index_ths (
    ts_code     VARCHAR(20) PRIMARY KEY,  -- 代码
    name        VARCHAR(80),  -- 名称
    count       INTEGER,  -- 成分数量
    exchange    VARCHAR(8),  -- 交易所
    list_date   DATE,  -- 上市日
    type        VARCHAR(8),          -- N 概念 / I 行业 / R 地域 / S 风格
    data_source VARCHAR(16) NOT NULL DEFAULT 'tushare',  -- 数据来源
    fetched_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 抓取时间
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 创建时间
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()  -- 更新时间
);
COMMENT ON TABLE index_ths IS 'THS 概念/行业分类（Tushare ths_index）';

CREATE TABLE IF NOT EXISTS index_ths_daily (
    ts_code       VARCHAR(20) NOT NULL,  -- 代码
    trade_date    DATE        NOT NULL,  -- 交易日期
    open          NUMERIC(20,4),  -- 开盘价；2026-11-09 由 (14,4) 放宽
    high          NUMERIC(20,4),  -- 最高价；源值实测达 1.02e10
    low           NUMERIC(20,4),  -- 最低价
    close         NUMERIC(20,4),  -- 收盘价
    pre_close     NUMERIC(20,4),  -- 前收盘价
    avg_price     NUMERIC(20,4),  -- 平均价
    change        NUMERIC(20,4),  -- 涨跌额
    pct_change    NUMERIC(20,4),  -- 涨跌幅（%）；源值实测达 2.5e7
    vol           NUMERIC(20,2),  -- 成交量
    turnover_rate NUMERIC(20,4),  -- 换手率（%）
    data_source   VARCHAR(16) NOT NULL DEFAULT 'tushare',  -- 数据来源
    fetched_at    TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 抓取时间
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 创建时间
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 更新时间
    PRIMARY KEY (ts_code, trade_date)
);
COMMENT ON TABLE index_ths_daily IS 'THS 概念日线（Tushare ths_daily）；源不返回 total_mv/float_mv';

CREATE TABLE IF NOT EXISTS index_ths_member (
    snapshot_date DATE        NOT NULL,  -- 快照日期
    index_code    VARCHAR(20) NOT NULL,  -- 指数代码
    con_code      VARCHAR(12) NOT NULL,  -- 成分代码
    con_name      VARCHAR(40),  -- 成分名称
    data_source   VARCHAR(16) NOT NULL DEFAULT 'tushare',  -- 数据来源
    fetched_at    TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 抓取时间
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 创建时间
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 更新时间
    PRIMARY KEY (snapshot_date, index_code, con_code)
);
CREATE INDEX IF NOT EXISTS idx_ths_member_con ON index_ths_member(con_code, snapshot_date);
COMMENT ON TABLE index_ths_member IS 'NON_PIT：ths_member 只返回 ts_code/con_code/con_name（无 in/out_date、无 weight），只能按日快照前向使用';

CREATE TABLE IF NOT EXISTS stock_moneyflow_ext (
    trade_date           DATE        NOT NULL,  -- 交易日期
    ts_code              VARCHAR(12) NOT NULL,  -- 代码
    source               VARCHAR(8)  NOT NULL,   -- 来源/口径；dc / ths
    name                 VARCHAR(40),  -- 名称
    pct_change           NUMERIC(10,4),  -- 涨跌幅（%）
    close                NUMERIC(12,4),  -- 收盘价
    latest               NUMERIC(12,4),          -- 最新价；THS
    net_amount           NUMERIC(20,2),  -- 净额
    net_amount_rate      NUMERIC(12,6),          -- 净额占比；DC
    net_d5_amount        NUMERIC(20,2),          -- 5日净额；THS
    buy_elg_amount       NUMERIC(20,2),          -- 超大单买入额；DC
    buy_elg_amount_rate  NUMERIC(12,6),  -- 超大单买入占比
    buy_lg_amount        NUMERIC(20,2),  -- 大单买入额
    buy_lg_amount_rate   NUMERIC(12,6),  -- 大单买入占比
    buy_md_amount        NUMERIC(20,2),  -- 中单买入额
    buy_md_amount_rate   NUMERIC(12,6),  -- 中单买入占比
    buy_sm_amount        NUMERIC(20,2),  -- 小单买入额
    buy_sm_amount_rate   NUMERIC(12,6),  -- 小单买入占比
    data_source          VARCHAR(16) NOT NULL DEFAULT 'tushare',  -- 数据来源
    fetched_at           TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 抓取时间
    created_at           TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 创建时间
    updated_at           TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 更新时间
    PRIMARY KEY (trade_date, ts_code, source)
);
COMMENT ON TABLE stock_moneyflow_ext IS '个股资金流扩展（Tushare moneyflow_dc / moneyflow_ths）；两口径字段并集，缺失侧为 NULL';

CREATE TABLE IF NOT EXISTS stock_moneyflow_ind (
    trade_date          DATE        NOT NULL,  -- 交易日期
    ts_code             VARCHAR(20) NOT NULL,  -- 代码
    source              VARCHAR(12) NOT NULL,   -- 来源/口径；ind_dc / ind_ths / cnt_ths
    content_type        VARCHAR(20),  -- 内容类型
    name                VARCHAR(80),  -- 名称
    industry            VARCHAR(80),  -- 所属行业
    lead_stock          VARCHAR(40),  -- 领涨股
    close               NUMERIC(14,4),  -- 收盘价
    close_price         NUMERIC(14,4),  -- 收盘价/指数点位
    pct_change          NUMERIC(10,4),  -- 涨跌幅（%）
    industry_index      NUMERIC(14,4),  -- 行业指数点位
    company_num         INTEGER,  -- 公司家数
    pct_change_stock    NUMERIC(10,4),  -- 领涨股涨跌幅（%）
    net_buy_amount      NUMERIC(20,2),  -- 净买入额
    net_sell_amount     NUMERIC(20,2),  -- 净卖出额
    net_amount          NUMERIC(20,2),  -- 净额
    net_amount_rate     NUMERIC(12,6),  -- 净额占比
    buy_elg_amount      NUMERIC(20,2),  -- 超大单买入额
    buy_elg_amount_rate NUMERIC(12,6),  -- 超大单买入占比
    buy_lg_amount       NUMERIC(20,2),  -- 大单买入额
    buy_lg_amount_rate  NUMERIC(12,6),  -- 大单买入占比
    buy_md_amount       NUMERIC(20,2),  -- 中单买入额
    buy_md_amount_rate  NUMERIC(12,6),  -- 中单买入占比
    buy_sm_amount       NUMERIC(20,2),  -- 小单买入额
    buy_sm_amount_rate  NUMERIC(12,6),  -- 小单买入占比
    buy_sm_amount_stock VARCHAR(200),  -- 小单净买入最大股
    rank                INTEGER,  -- 排名
    data_source         VARCHAR(16) NOT NULL DEFAULT 'tushare',  -- 数据来源
    fetched_at          TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 抓取时间
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 创建时间
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 更新时间
    PRIMARY KEY (trade_date, ts_code, source)
);
COMMENT ON TABLE stock_moneyflow_ind IS '板块/行业/概念资金流（Tushare moneyflow_ind_dc / ind_ths / cnt_ths）';

CREATE TABLE IF NOT EXISTS market_daily_info (
    trade_date  DATE        NOT NULL,  -- 交易日期
    ts_code     VARCHAR(40) NOT NULL,   -- 沪：SH_A...；深：接口返回的中文板块名
    source      VARCHAR(8)  NOT NULL,   -- 来源/口径；sse / szse
    ts_name     VARCHAR(40),  -- 名称
    com_count   INTEGER,                -- sz 的 count 映射到此
    total_share NUMERIC(20,4),  -- 总股本
    float_share NUMERIC(20,4),  -- 流通股本
    total_mv    NUMERIC(20,2),  -- 总市值
    float_mv    NUMERIC(20,2),  -- 流通市值
    amount      NUMERIC(20,2),  -- 成交额
    vol         NUMERIC(20,2),  -- 成交量
    trans_count BIGINT,  -- 成交笔数
    pe          NUMERIC(12,4),  -- 市盈率
    tr          NUMERIC(12,6),  -- 换手率
    exchange    VARCHAR(8),  -- 交易所
    data_source VARCHAR(16) NOT NULL DEFAULT 'tushare',  -- 数据来源
    fetched_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 抓取时间
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 创建时间
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 更新时间
    PRIMARY KEY (trade_date, ts_code, source)
);
COMMENT ON TABLE market_daily_info IS '沪深每日交易统计（Tushare daily_info / sz_daily_info）；深市 ts_code 为接口返回的板块名';

-- ---------- P1 大宗 / 全球指数 / 期货 / 期权 / 转债 / 北向十大 ----------

CREATE TABLE IF NOT EXISTS stock_block_trade (
    id          BIGSERIAL PRIMARY KEY,  -- 自增主键
    trade_date  DATE        NOT NULL,  -- 交易日期
    ts_code     VARCHAR(12) NOT NULL,  -- 代码
    price       NUMERIC(12,4),  -- 成交价
    vol         NUMERIC(20,4),  -- 成交量
    amount      NUMERIC(20,2),  -- 成交额
    buyer       VARCHAR(200) NOT NULL DEFAULT '',  -- 买方营业部
    seller      VARCHAR(200) NOT NULL DEFAULT '',  -- 卖方营业部
    data_source VARCHAR(16) NOT NULL DEFAULT 'tushare',  -- 数据来源
    fetched_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 抓取时间
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 创建时间
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 更新时间
    UNIQUE (trade_date, ts_code, price, vol, buyer, seller)
);
COMMENT ON TABLE stock_block_trade IS '大宗交易（Tushare block_trade）';

CREATE TABLE IF NOT EXISTS index_global_daily (
    ts_code    VARCHAR(20) NOT NULL,  -- 代码
    trade_date DATE        NOT NULL,   -- 指数本地交易日
    open       NUMERIC(14,4),  -- 开盘价
    high       NUMERIC(14,4),  -- 最高价
    low        NUMERIC(14,4),  -- 最低价
    close      NUMERIC(14,4),  -- 收盘价
    pre_close  NUMERIC(14,4),  -- 前收盘价
    change     NUMERIC(14,4),  -- 涨跌额
    pct_chg    NUMERIC(10,4),  -- 涨跌幅（%）
    swing      NUMERIC(10,4),  -- 振幅（%）
    vol        NUMERIC(20,2),  -- 成交量
    data_source VARCHAR(16) NOT NULL DEFAULT 'tushare',  -- 数据来源
    fetched_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 抓取时间
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 创建时间
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 更新时间
    PRIMARY KEY (ts_code, trade_date)
);
COMMENT ON TABLE index_global_daily IS '国际指数（Tushare index_global）；源不返回 amount';

CREATE TABLE IF NOT EXISTS fut_basic (
    ts_code         VARCHAR(20) PRIMARY KEY,  -- 代码
    symbol          VARCHAR(20),  -- 品种代码
    exchange        VARCHAR(10),  -- 交易所
    name            VARCHAR(80),  -- 名称
    fut_code        VARCHAR(20),  -- 品种代码
    multiplier      NUMERIC(12,4),  -- 合约乘数
    trade_unit      VARCHAR(20),  -- 交易单位
    per_unit        NUMERIC(12,4),  -- 每手数量
    quote_unit      VARCHAR(20),  -- 报价单位
    quote_unit_desc VARCHAR(40),  -- 报价单位说明
    d_mode_desc     VARCHAR(80),  -- 交割方式说明
    list_date       DATE,  -- 上市日
    delist_date     DATE,  -- 退市日
    d_month         VARCHAR(10),  -- 交割月份
    last_ddate      DATE,  -- 最后交割日
    data_source     VARCHAR(16) NOT NULL DEFAULT 'tushare',  -- 数据来源
    fetched_at      TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 抓取时间
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 创建时间
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()  -- 更新时间
);
COMMENT ON TABLE fut_basic IS '期货合约信息（Tushare fut_basic）';

CREATE TABLE IF NOT EXISTS fut_daily (
    ts_code     VARCHAR(20) NOT NULL,  -- 代码
    trade_date  DATE        NOT NULL,  -- 交易日期
    pre_close   NUMERIC(14,4),  -- 前收盘价
    pre_settle  NUMERIC(14,4),  -- 前结算价
    open        NUMERIC(14,4),  -- 开盘价
    high        NUMERIC(14,4),  -- 最高价
    low         NUMERIC(14,4),  -- 最低价
    close       NUMERIC(14,4),  -- 收盘价
    settle      NUMERIC(14,4),  -- 结算价
    change1     NUMERIC(14,4),  -- 涨跌1
    change2     NUMERIC(14,4),  -- 涨跌2
    vol         NUMERIC(20,2),  -- 成交量
    amount      NUMERIC(20,2),  -- 成交额
    oi          NUMERIC(20,2),  -- 持仓量
    oi_chg      NUMERIC(20,2),  -- 持仓变化
    data_source VARCHAR(16) NOT NULL DEFAULT 'tushare',  -- 数据来源
    fetched_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 抓取时间
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 创建时间
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 更新时间
    PRIMARY KEY (ts_code, trade_date)
);
COMMENT ON TABLE fut_daily IS '期货日线（Tushare fut_daily）；源不返回 delv_settle';

CREATE TABLE IF NOT EXISTS fut_holding (
    trade_date  DATE        NOT NULL,  -- 交易日期
    symbol      VARCHAR(20) NOT NULL,  -- 品种代码
    broker      VARCHAR(80) NOT NULL,  -- 会员/经纪商
    exchange    VARCHAR(10) NOT NULL DEFAULT '',  -- 交易所
    vol         INTEGER,  -- 成交量
    vol_chg     INTEGER,  -- 仓单变化
    long_hld    INTEGER,  -- 多头持仓量
    long_chg    INTEGER,  -- 多头持仓变化
    short_hld   INTEGER,  -- 空头持仓量
    short_chg   INTEGER,  -- 空头持仓变化
    data_source VARCHAR(16) NOT NULL DEFAULT 'tushare',  -- 数据来源
    fetched_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 抓取时间
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 创建时间
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 更新时间
    PRIMARY KEY (trade_date, symbol, broker, exchange)
);
COMMENT ON TABLE fut_holding IS '期货持仓排名（Tushare fut_holding）；exchange 由请求参数补齐';

CREATE TABLE IF NOT EXISTS fut_wsr (
    id          BIGSERIAL PRIMARY KEY,  -- 自增主键
    trade_date  DATE        NOT NULL,  -- 交易日期
    symbol      VARCHAR(20) NOT NULL,  -- 品种代码
    fut_name    VARCHAR(80) NOT NULL DEFAULT '',  -- 品种名称
    warehouse   VARCHAR(120) NOT NULL DEFAULT '',  -- 仓库
    pre_vol     INTEGER,  -- 昨日仓单量
    vol         INTEGER,  -- 成交量
    vol_chg     INTEGER,  -- 仓单变化
    unit        VARCHAR(20) NOT NULL DEFAULT '',  -- 单位
    exchange    VARCHAR(10) NOT NULL DEFAULT '',  -- 交易所
    data_source VARCHAR(16) NOT NULL DEFAULT 'tushare',  -- 数据来源
    fetched_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 抓取时间
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 创建时间
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 更新时间
    UNIQUE (trade_date, symbol, warehouse, fut_name, unit, exchange)
);
COMMENT ON TABLE fut_wsr IS '期货仓单日报（Tushare fut_wsr）；源字段比旧设计少，按实调建表';

CREATE TABLE IF NOT EXISTS fut_settle (
    ts_code               VARCHAR(20) NOT NULL,  -- 代码
    trade_date            DATE        NOT NULL,  -- 交易日期
    settle                NUMERIC(14,4),  -- 结算价
    trading_fee_rate      NUMERIC(12,6),  -- 交易手续费率
    trading_fee           NUMERIC(14,4),  -- 交易手续费
    delivery_fee          NUMERIC(14,4),  -- 交割手续费
    b_hedging_margin_rate NUMERIC(10,6),  -- 买套保保证金率
    s_hedging_margin_rate NUMERIC(10,6),  -- 卖套保保证金率
    long_margin_rate      NUMERIC(10,6),  -- 多头保证金率
    short_margin_rate     NUMERIC(10,6),  -- 空头保证金率
    data_source           VARCHAR(16) NOT NULL DEFAULT 'tushare',  -- 数据来源
    fetched_at            TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 抓取时间
    created_at            TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 创建时间
    updated_at            TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 更新时间
    PRIMARY KEY (ts_code, trade_date)
);
COMMENT ON TABLE fut_settle IS '期货每日结算参数（Tushare fut_settle）；源不返回 offset_today_fee/exchange';

CREATE TABLE IF NOT EXISTS fut_mapping (
    ts_code         VARCHAR(20) NOT NULL,  -- 代码
    trade_date      DATE        NOT NULL,  -- 交易日期
    mapping_ts_code VARCHAR(20),  -- 映射合约代码
    data_source     VARCHAR(16) NOT NULL DEFAULT 'tushare',  -- 数据来源
    fetched_at      TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 抓取时间
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 创建时间
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 更新时间
    PRIMARY KEY (ts_code, trade_date)
);
COMMENT ON TABLE fut_mapping IS '主力与连续合约映射（Tushare fut_mapping）';

CREATE TABLE IF NOT EXISTS fut_index_daily (
    ts_code    VARCHAR(20) NOT NULL,  -- 代码
    trade_date DATE        NOT NULL,  -- 交易日期
    close      NUMERIC(14,4),  -- 收盘价
    open       NUMERIC(14,4),  -- 开盘价
    high       NUMERIC(14,4),  -- 最高价
    low        NUMERIC(14,4),  -- 最低价
    pre_close  NUMERIC(14,4),  -- 前收盘价
    change     NUMERIC(14,4),  -- 涨跌额
    pct_chg    NUMERIC(10,4),  -- 涨跌幅（%）
    vol        NUMERIC(20,2),  -- 成交量
    amount     NUMERIC(20,2),  -- 成交额
    data_source VARCHAR(16) NOT NULL DEFAULT 'tushare',  -- 数据来源
    fetched_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 抓取时间
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 创建时间
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 更新时间
    PRIMARY KEY (ts_code, trade_date)
);
COMMENT ON TABLE fut_index_daily IS '南华期货指数日线（Tushare fut_index_daily）';

CREATE TABLE IF NOT EXISTS opt_basic (
    ts_code        VARCHAR(24) PRIMARY KEY,  -- 代码
    symbol         VARCHAR(40),  -- 品种代码
    exchange       VARCHAR(10),  -- 交易所
    name           VARCHAR(100),  -- 名称
    per_unit       VARCHAR(20),  -- 每手数量
    opt_code       VARCHAR(40),  -- 期权代码
    opt_type       VARCHAR(10),  -- 期权类型
    call_put       CHAR(1),  -- 看涨/看跌
    exercise_type  VARCHAR(10),  -- 行权方式
    exercise_price NUMERIC(14,4),  -- 行权价
    opt_multiplier NUMERIC(12,4),  -- 合约乘数
    s_month        VARCHAR(10),  -- 合约月份
    maturity_date  DATE,  -- 到期日
    list_price     NUMERIC(14,4),  -- 挂牌基准价
    list_date      DATE,  -- 上市日
    delist_date    DATE,  -- 退市日
    last_edate     DATE,  -- 最后行权日
    last_ddate     DATE,  -- 最后交割日
    quote_unit     VARCHAR(20),  -- 报价单位
    min_price_chg  VARCHAR(20),  -- 最小价格变动
    data_source    VARCHAR(16) NOT NULL DEFAULT 'tushare',  -- 数据来源
    fetched_at     TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 抓取时间
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 创建时间
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT now()  -- 更新时间
);
COMMENT ON TABLE opt_basic IS '期权合约信息（Tushare opt_basic）';

CREATE TABLE IF NOT EXISTS opt_daily (
    ts_code    VARCHAR(24) NOT NULL,  -- 代码
    trade_date DATE        NOT NULL,  -- 交易日期
    exchange   VARCHAR(10),  -- 交易所
    pre_settle NUMERIC(14,4),  -- 前结算价
    pre_close  NUMERIC(14,4),  -- 前收盘价
    open       NUMERIC(14,4),  -- 开盘价
    high       NUMERIC(14,4),  -- 最高价
    low        NUMERIC(14,4),  -- 最低价
    close      NUMERIC(14,4),  -- 收盘价
    settle     NUMERIC(14,4),  -- 结算价
    vol        NUMERIC(20,2),  -- 成交量
    amount     NUMERIC(20,2),  -- 成交额
    oi         NUMERIC(20,2),  -- 持仓量
    data_source VARCHAR(16) NOT NULL DEFAULT 'tushare',  -- 数据来源
    fetched_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 抓取时间
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 创建时间
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 更新时间
    PRIMARY KEY (ts_code, trade_date)
);
COMMENT ON TABLE opt_daily IS '期权日线（Tushare opt_daily）；接口不含 IV/Greeks';

CREATE TABLE IF NOT EXISTS cb_basic (
    ts_code          VARCHAR(20) PRIMARY KEY,  -- 代码
    bond_full_name   VARCHAR(120),  -- 债券全称
    bond_short_name  VARCHAR(60),  -- 债券简称
    cb_type          VARCHAR(10),  -- 转债类型
    cb_code          VARCHAR(20),  -- 转债代码
    stk_code         VARCHAR(12),  -- 正股代码
    stk_short_name   VARCHAR(60),  -- 正股简称
    maturity         NUMERIC(8,4),  -- 期限（年）
    par              NUMERIC(12,4),  -- 面值
    issue_price      NUMERIC(12,4),  -- 发行价
    issue_size       NUMERIC(20,4),  -- 发行规模
    remain_size      NUMERIC(20,4),  -- 剩余规模
    value_date       DATE,  -- 起息日
    maturity_date    DATE,  -- 到期日
    rate_type        VARCHAR(20),  -- 利率类型
    coupon_rate      NUMERIC(10,6),  -- 票面利率
    add_rate         NUMERIC(10,6),  -- 补偿利率
    pay_per_year     INTEGER,  -- 年付息次数
    list_date        DATE,  -- 上市日
    delist_date      DATE,  -- 退市日
    exchange         VARCHAR(10),  -- 交易所
    conv_start_date  DATE,  -- 转股起始日
    conv_end_date    DATE,  -- 转股结束日
    conv_stop_date   DATE,  -- 转股停止日
    first_conv_price NUMERIC(12,4),  -- 初始转股价
    conv_price       NUMERIC(12,4),  -- 最新转股价
    rate_clause      TEXT,  -- 利率条款
    data_source      VARCHAR(16) NOT NULL DEFAULT 'tushare',  -- 数据来源
    fetched_at       TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 抓取时间
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 创建时间
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT now()  -- 更新时间
);
COMMENT ON TABLE cb_basic IS '可转债基础信息（Tushare cb_basic）；源只返回 rate_clause，其余条款字段不建';

CREATE TABLE IF NOT EXISTS cb_issue (
    ts_code               VARCHAR(20) PRIMARY KEY,  -- 代码
    ann_date              DATE,  -- 公告日期
    res_ann_date          DATE,  -- 预案公告日
    plan_issue_size       NUMERIC(20,4),  -- 计划发行规模
    issue_size            NUMERIC(20,4),  -- 发行规模
    issue_price           NUMERIC(12,4),  -- 发行价
    issue_type            VARCHAR(20),  -- 发行方式
    onl_code              VARCHAR(20),  -- 网上申购代码
    onl_name              VARCHAR(60),  -- 网上申购名称
    onl_date              DATE,  -- 网上申购日
    onl_size              NUMERIC(20,4),  -- 网上发行规模
    onl_pch_vol           NUMERIC(20,4),  -- 网上申购量
    onl_pch_num           INTEGER,  -- 网上申购户数
    onl_pch_excess        NUMERIC(20,4),  -- 网上超额认购倍数
    shd_ration_code       VARCHAR(20),  -- 老股东配售代码
    shd_ration_name       VARCHAR(60),  -- 配售名称
    shd_ration_date       DATE,  -- 配售日期
    shd_ration_record_date DATE,  -- 配售登记日
    shd_ration_pay_date   DATE,  -- 配售缴款日
    shd_ration_price      NUMERIC(12,4),  -- 配售价格
    shd_ration_ratio      NUMERIC(12,6),  -- 配售比例
    shd_ration_size       NUMERIC(20,4),  -- 配售规模
    offl_size             NUMERIC(20,4),  -- 网下发行规模
    data_source           VARCHAR(16) NOT NULL DEFAULT 'tushare',  -- 数据来源
    fetched_at            TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 抓取时间
    created_at            TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 创建时间
    updated_at            TIMESTAMPTZ NOT NULL DEFAULT now()  -- 更新时间
);
COMMENT ON TABLE cb_issue IS '可转债发行（Tushare cb_issue）；按实调字段建表';

CREATE TABLE IF NOT EXISTS cb_call (
    id            BIGSERIAL PRIMARY KEY,  -- 自增主键
    ts_code       VARCHAR(20) NOT NULL,  -- 代码
    call_type     VARCHAR(20) NOT NULL,  -- 赎回类型
    is_call       VARCHAR(20),  -- 是否赎回
    ann_date      DATE        NOT NULL DEFAULT DATE '1900-01-01',  -- 公告日期
    call_date     DATE,  -- 赎回日
    call_price    NUMERIC(12,4),  -- 赎回价
    call_price_tax NUMERIC(12,4),  -- 税前赎回价
    call_vol      NUMERIC(20,4),  -- 赎回数量
    call_amount   NUMERIC(20,2),  -- 赎回金额
    payment_date  DATE,  -- 兑付日
    call_reg_date DATE,  -- 赎回登记日
    data_source   VARCHAR(16) NOT NULL DEFAULT 'tushare',  -- 数据来源
    fetched_at    TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 抓取时间
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 创建时间
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 更新时间
    UNIQUE (ts_code, call_type, ann_date)
);
COMMENT ON TABLE cb_call IS '可转债赎回（Tushare cb_call）';

CREATE TABLE IF NOT EXISTS cb_daily (
    ts_code    VARCHAR(20) NOT NULL,  -- 代码
    trade_date DATE        NOT NULL,  -- 交易日期
    pre_close  NUMERIC(12,4),  -- 前收盘价
    open       NUMERIC(12,4),  -- 开盘价
    high       NUMERIC(12,4),  -- 最高价
    low        NUMERIC(12,4),  -- 最低价
    close      NUMERIC(12,4),  -- 收盘价
    change     NUMERIC(12,4),  -- 涨跌额
    pct_chg    NUMERIC(10,4),  -- 涨跌幅（%）
    vol        NUMERIC(20,2),  -- 成交量
    amount     NUMERIC(20,2),  -- 成交额
    data_source VARCHAR(16) NOT NULL DEFAULT 'tushare',  -- 数据来源
    fetched_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 抓取时间
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 创建时间
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 更新时间
    PRIMARY KEY (ts_code, trade_date)
);
COMMENT ON TABLE cb_daily IS '可转债行情（Tushare cb_daily）；源不返回 bond_value/cb_value 等 4 个估值字段';

CREATE TABLE IF NOT EXISTS cb_share (
    ts_code              VARCHAR(20) NOT NULL,  -- 代码
    end_date             DATE        NOT NULL,  -- 结束日
    bond_short_name      VARCHAR(60),  -- 债券简称
    publish_date         DATE,  -- 公告日期
    issue_size           NUMERIC(20,4),  -- 发行规模
    convert_price_initial NUMERIC(12,4),  -- 初始转股价
    convert_price        NUMERIC(12,4),  -- 最新转股价
    convert_val          NUMERIC(20,2),  -- 转股金额
    convert_vol          NUMERIC(20,4),  -- 转股数量
    convert_ratio        NUMERIC(12,6),  -- 转股比例
    acc_convert_val      NUMERIC(20,2),  -- 累计转股金额
    acc_convert_vol      NUMERIC(20,4),  -- 累计转股数量
    acc_convert_ratio    NUMERIC(12,6),  -- 累计转股比例
    remain_size          NUMERIC(20,4),  -- 剩余规模
    total_shares         NUMERIC(20,4),  -- 总股本
    data_source          VARCHAR(16) NOT NULL DEFAULT 'tushare',  -- 数据来源
    fetched_at           TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 抓取时间
    created_at           TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 创建时间
    updated_at           TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 更新时间
    PRIMARY KEY (ts_code, end_date)
);
COMMENT ON TABLE cb_share IS '可转债转股结果（Tushare cb_share）；publish_date 为 PIT 字段';

CREATE TABLE IF NOT EXISTS cb_rating (
    ts_code         VARCHAR(20) NOT NULL,  -- 代码
    rating_date     DATE        NOT NULL,  -- 评级日期
    rating_com_name VARCHAR(80) NOT NULL,  -- 评级机构
    ann_date        DATE,  -- 公告日期
    rating_way      VARCHAR(40),  -- 评级方式
    rating_type     VARCHAR(40),  -- 评级类型
    rating          VARCHAR(10),  -- 评级
    rating_outlook  VARCHAR(40),  -- 评级展望
    data_source     VARCHAR(16) NOT NULL DEFAULT 'tushare',  -- 数据来源
    fetched_at      TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 抓取时间
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 创建时间
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 更新时间
    PRIMARY KEY (ts_code, rating_date, rating_com_name)
);
COMMENT ON TABLE cb_rating IS '可转债评级（Tushare cb_rating）';

CREATE TABLE IF NOT EXISTS stock_hsgt_top10 (
    trade_date  DATE        NOT NULL,  -- 交易日期
    ts_code     VARCHAR(12) NOT NULL,  -- 代码
    name        VARCHAR(40),  -- 名称
    close       NUMERIC(12,4),  -- 收盘价
    change      NUMERIC(12,4),  -- 涨跌额
    rank        INTEGER,  -- 排名
    market_type VARCHAR(8),  -- 市场类型
    amount      NUMERIC(20,2),  -- 成交额
    net_amount  NUMERIC(20,2),  -- 净额
    buy         NUMERIC(20,2),  -- 买入额
    sell         NUMERIC(20,2),  -- 卖出额
    data_source VARCHAR(16) NOT NULL DEFAULT 'tushare',  -- 数据来源
    fetched_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 抓取时间
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 创建时间
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 更新时间
    PRIMARY KEY (trade_date, ts_code)
);
COMMENT ON TABLE stock_hsgt_top10 IS '沪深股通十大成交股（Tushare hsgt_top10）；market_type 1=沪股通 3=深股通';

-- ---------- P2 事件 / 港美股 / 基金 ----------

CREATE TABLE IF NOT EXISTS stock_pledge_detail (
    id             BIGSERIAL PRIMARY KEY,  -- 自增主键
    ts_code        VARCHAR(12) NOT NULL,  -- 代码
    ann_date       DATE        NOT NULL DEFAULT DATE '1900-01-01',  -- 公告日期
    holder_name    VARCHAR(200) NOT NULL DEFAULT '',  -- 股东名称
    pledge_amount  NUMERIC(20,4),  -- 质押数量
    start_date     DATE        NOT NULL DEFAULT DATE '1900-01-01',  -- 起始日
    end_date       DATE,  -- 结束日
    is_release     VARCHAR(8),  -- 是否解押
    release_date   DATE,  -- 解押日
    pledgor        VARCHAR(200),  -- 出质人
    holding_amount NUMERIC(20,4),  -- 持股数量
    pledged_amount NUMERIC(20,4),  -- 质押数量
    p_total_ratio  NUMERIC(12,6),  -- 占总股本比例
    h_total_ratio  NUMERIC(12,6),  -- 占持股比例
    is_buyback     VARCHAR(8),  -- 是否回购
    data_source    VARCHAR(16) NOT NULL DEFAULT 'tushare',  -- 数据来源
    fetched_at     TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 抓取时间
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 创建时间
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 更新时间
    UNIQUE (ts_code, ann_date, holder_name, start_date)
);
COMMENT ON TABLE stock_pledge_detail IS '股权质押明细（Tushare pledge_detail）；空公告/起始日以 1900-01-01 占位';

CREATE TABLE IF NOT EXISTS stock_repurchase (
    id          BIGSERIAL PRIMARY KEY,  -- 自增主键
    ts_code     VARCHAR(12) NOT NULL,  -- 代码
    ann_date    DATE        NOT NULL DEFAULT DATE '1900-01-01',  -- 公告日期
    end_date    DATE        NOT NULL DEFAULT DATE '1900-01-01',  -- 结束日
    proc        VARCHAR(40) NOT NULL DEFAULT '',  -- 进度
    exp_date    DATE,  -- 到期日
    vol         NUMERIC(20,4),  -- 成交量
    amount      NUMERIC(20,2),  -- 成交额
    high_limit  NUMERIC(12,4),  -- 价格上限
    low_limit   NUMERIC(12,4),  -- 价格下限
    data_source VARCHAR(16) NOT NULL DEFAULT 'tushare',  -- 数据来源
    fetched_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 抓取时间
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 创建时间
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 更新时间
    UNIQUE (ts_code, ann_date, end_date, proc)
);
COMMENT ON TABLE stock_repurchase IS '股票回购（Tushare repurchase）';

CREATE TABLE IF NOT EXISTS stock_surv (
    id            BIGSERIAL PRIMARY KEY,  -- 自增主键
    ts_code       VARCHAR(12) NOT NULL,  -- 代码
    name          VARCHAR(40),  -- 名称
    surv_date     DATE        NOT NULL DEFAULT DATE '1900-01-01',  -- 调研日期
    fund_visitors NUMERIC(20,4),  -- 参与机构数
    rece_place    VARCHAR(120),  -- 接待地点
    rece_mode     VARCHAR(80),  -- 接待方式
    rece_org      VARCHAR(200) NOT NULL DEFAULT '',  -- 接待机构
    org_type      VARCHAR(80),  -- 机构类型
    comp_rece     VARCHAR(200),  -- 公司接待人员
    data_source   VARCHAR(16) NOT NULL DEFAULT 'tushare',  -- 数据来源
    fetched_at    TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 抓取时间
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 创建时间
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 更新时间
    UNIQUE (ts_code, surv_date, rece_org)
);
COMMENT ON TABLE stock_surv IS '机构调研（Tushare stk_surv）；源不返回 content，返回 comp_rece/rece_place';

CREATE TABLE IF NOT EXISTS stock_kpl_list (
    ts_code        VARCHAR(12) NOT NULL,  -- 代码
    trade_date     DATE        NOT NULL,  -- 交易日期
    name           VARCHAR(40),  -- 名称
    lu_time        VARCHAR(20),  -- 涨停时间
    ld_time        VARCHAR(20),  -- 跌停时间
    open_time      VARCHAR(20),  -- 开板时间
    last_time      VARCHAR(20),  -- 最后封板时间
    lu_desc        VARCHAR(200),  -- 涨停原因
    tag            VARCHAR(40) NOT NULL,  -- 榜单标签
    theme          VARCHAR(200),  -- 主题
    net_change     NUMERIC(20,2),  -- 净额变化
    bid_amount     NUMERIC(20,2),  -- 封单额
    status         VARCHAR(20),  -- 榜单状态
    bid_change     NUMERIC(20,2),  -- 封单变化
    bid_turnover   NUMERIC(20,2),  -- 封单成交比
    lu_bid_vol     NUMERIC(20,4),  -- 涨停封单量
    pct_chg        NUMERIC(10,4),  -- 涨跌幅（%）
    bid_pct_chg    NUMERIC(10,4),  -- 封单涨跌幅（%）
    rt_pct_chg     NUMERIC(10,4),  -- 实时涨跌幅（%）
    limit_order    NUMERIC(20,4),  -- 封单量
    amount         NUMERIC(20,2),  -- 成交额
    turnover_rate  NUMERIC(20,4),  -- 换手率（%）；2026-11-09 由 (10,4) 放宽，源值实测达 4.16e8
    free_float     NUMERIC(20,4),  -- 自由流通量
    lu_limit_order NUMERIC(20,4),  -- 涨停封单额
    data_source    VARCHAR(16) NOT NULL DEFAULT 'tushare',  -- 数据来源
    fetched_at     TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 抓取时间
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 创建时间
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 更新时间
    PRIMARY KEY (trade_date, ts_code, tag)
);
COMMENT ON TABLE stock_kpl_list IS '开盘啦榜单（Tushare kpl_list）；tag=涨停/跌停/炸板等';

CREATE TABLE IF NOT EXISTS stock_hm_list (
    name        VARCHAR(200) PRIMARY KEY,  -- 名称
    description TEXT,               -- 源字段名 desc（保留字，改名）
    orgs        JSONB,  -- 关联营业部
    data_source VARCHAR(16) NOT NULL DEFAULT 'tushare',  -- 数据来源
    fetched_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 抓取时间
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 创建时间
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()  -- 更新时间
);
COMMENT ON TABLE stock_hm_list IS '游资名录（Tushare hm_list）；orgs 原样存 JSONB';

CREATE TABLE IF NOT EXISTS macro_eco_cal (
    id          BIGSERIAL PRIMARY KEY,  -- 自增主键
    event_date  DATE        NOT NULL,  -- 事件日期
    event_time  VARCHAR(20),  -- 事件时间
    currency    VARCHAR(8)  NOT NULL DEFAULT '',  -- 币种
    country     VARCHAR(40),  -- 国家
    event       VARCHAR(200) NOT NULL,  -- 事件名称
    value       VARCHAR(40),  -- 公布值
    pre_value   VARCHAR(40),  -- 前值
    fore_value  VARCHAR(40),  -- 预测值
    data_source VARCHAR(16) NOT NULL DEFAULT 'tushare',  -- 数据来源
    fetched_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 抓取时间
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 创建时间
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 更新时间
    UNIQUE (event_date, currency, event)
);
COMMENT ON TABLE macro_eco_cal IS '财经日历（Tushare eco_cal）；源字段 date/time 改名 event_date/event_time';

CREATE TABLE IF NOT EXISTS hk_basic (
    ts_code     VARCHAR(20) PRIMARY KEY,  -- 代码
    name        VARCHAR(80),  -- 名称
    fullname    VARCHAR(200),  -- 公司全称
    enname      VARCHAR(200),  -- 英文名称
    cn_spell    VARCHAR(80),  -- 拼音简称
    market      VARCHAR(20),  -- 市场
    list_status VARCHAR(8),  -- 上市状态
    list_date   DATE,  -- 上市日
    delist_date DATE,  -- 退市日
    trade_unit  NUMERIC(12,4),  -- 交易单位
    isin        VARCHAR(40),  -- ISIN代码
    curr_type   VARCHAR(8),  -- 币种
    data_source VARCHAR(16) NOT NULL DEFAULT 'tushare',  -- 数据来源
    fetched_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 抓取时间
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 创建时间
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()  -- 更新时间
);
COMMENT ON TABLE hk_basic IS '港股基础信息（Tushare hk_basic）';

CREATE TABLE IF NOT EXISTS hk_daily (
    ts_code    VARCHAR(20) NOT NULL,  -- 代码
    trade_date DATE        NOT NULL,  -- 交易日期
    open       NUMERIC(14,4),  -- 开盘价
    high       NUMERIC(14,4),  -- 最高价
    low        NUMERIC(14,4),  -- 最低价
    close      NUMERIC(14,4),  -- 收盘价
    pre_close  NUMERIC(14,4),  -- 前收盘价
    change     NUMERIC(14,4),  -- 涨跌额
    pct_chg    NUMERIC(10,4),  -- 涨跌幅（%）
    vol        NUMERIC(20,2),  -- 成交量
    amount     NUMERIC(20,2),  -- 成交额
    data_source VARCHAR(16) NOT NULL DEFAULT 'tushare',  -- 数据来源
    fetched_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 抓取时间
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 创建时间
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 更新时间
    PRIMARY KEY (ts_code, trade_date)
);
COMMENT ON TABLE hk_daily IS '港股日线（Tushare hk_daily）；接口限 1 次/小时';

CREATE TABLE IF NOT EXISTS us_basic (
    ts_code     VARCHAR(20) PRIMARY KEY,  -- 代码
    name        VARCHAR(200),  -- 名称
    enname      VARCHAR(200),  -- 英文名称
    classify    VARCHAR(40),  -- 分类
    list_date   DATE,  -- 上市日
    delist_date DATE,  -- 退市日
    data_source VARCHAR(16) NOT NULL DEFAULT 'tushare',  -- 数据来源
    fetched_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 抓取时间
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 创建时间
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()  -- 更新时间
);
COMMENT ON TABLE us_basic IS '美股基础信息（Tushare us_basic）';

CREATE TABLE IF NOT EXISTS us_daily (
    ts_code    VARCHAR(20) NOT NULL,  -- 代码
    trade_date DATE        NOT NULL,  -- 交易日期
    close      NUMERIC(14,4),  -- 收盘价
    open       NUMERIC(14,4),  -- 开盘价
    high       NUMERIC(14,4),  -- 最高价
    low        NUMERIC(14,4),  -- 最低价
    pre_close  NUMERIC(14,4),  -- 前收盘价
    pct_change NUMERIC(10,4),  -- 涨跌幅（%）
    vol        NUMERIC(20,2),  -- 成交量
    amount     NUMERIC(20,2),  -- 成交额
    vwap       NUMERIC(14,4),  -- 成交量加权均价
    data_source VARCHAR(16) NOT NULL DEFAULT 'tushare',  -- 数据来源
    fetched_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 抓取时间
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 创建时间
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 更新时间
    PRIMARY KEY (ts_code, trade_date)
);
COMMENT ON TABLE us_daily IS '美股日线（Tushare us_daily）；字段为 pct_change 非 pct_chg，源不返回 pe/pb';
CREATE TABLE IF NOT EXISTS ggt_daily (
    trade_date    DATE PRIMARY KEY,  -- 交易日期
    buy_amount    NUMERIC(20,2),  -- 买入金额
    buy_volume    NUMERIC(20,4),  -- 买入量
    sell_amount   NUMERIC(20,2),  -- 卖出金额
    sell_volume   NUMERIC(20,4),  -- 卖出量
    data_source   VARCHAR(16) NOT NULL DEFAULT 'tushare',  -- 数据来源
    fetched_at    TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 抓取时间
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 创建时间
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now()  -- 更新时间
);
COMMENT ON TABLE ggt_daily IS '港股通每日成交（Tushare ggt_daily）';

CREATE TABLE IF NOT EXISTS data_backfill_progress (
    data_type    VARCHAR(40) NOT NULL,  -- 数据类型
    trade_date   DATE        NOT NULL DEFAULT DATE '1900-01-01',  -- 交易日期
    period_key   VARCHAR(40) NOT NULL DEFAULT '',  -- 周期键
    status       VARCHAR(12) NOT NULL CHECK (status IN ('pending','running','done','failed','skipped')),  -- 回填状态
    rows_written BIGINT DEFAULT 0,  -- 写入行数
    error        TEXT,  -- 错误信息
    data_source  VARCHAR(16) NOT NULL DEFAULT 'tushare',  -- 数据来源
    fetched_at   TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 抓取时间
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 创建时间
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 更新时间
    PRIMARY KEY (data_type, trade_date, period_key)
);
COMMENT ON TABLE data_backfill_progress IS '回填断点续传（现有 data_sync_tasks 无 trade_date 列）';

-- 日频大表转 TimescaleDB 超表（唯一索引均含 trade_date）
SELECT create_hypertable('fx_daily', 'trade_date',
    chunk_time_interval => INTERVAL '30 days', if_not_exists => TRUE);
SELECT create_hypertable('fut_daily', 'trade_date',
    chunk_time_interval => INTERVAL '30 days', if_not_exists => TRUE);
SELECT create_hypertable('opt_daily', 'trade_date',
    chunk_time_interval => INTERVAL '30 days', if_not_exists => TRUE);
SELECT create_hypertable('cb_daily', 'trade_date',
    chunk_time_interval => INTERVAL '30 days', if_not_exists => TRUE);
SELECT create_hypertable('stock_cyq_perf', 'trade_date',
    chunk_time_interval => INTERVAL '30 days', if_not_exists => TRUE);
SELECT create_hypertable('stock_moneyflow_ext', 'trade_date',
    chunk_time_interval => INTERVAL '30 days', if_not_exists => TRUE);
SELECT create_hypertable('index_ths_daily', 'trade_date',
    chunk_time_interval => INTERVAL '30 days', if_not_exists => TRUE);

-- 冒烟修正：cb_call.is_call 实际值超过 4 字符，扩到 20。
ALTER TABLE cb_call ALTER COLUMN is_call TYPE VARCHAR(20);

-- 评审修正：stock_kpl_list 同一天同一股票可同时出现在涨停/炸板等榜单，
-- 主键必须含 tag，否则多标签会互相覆盖。
ALTER TABLE stock_kpl_list ALTER COLUMN tag SET NOT NULL;
ALTER TABLE stock_kpl_list DROP CONSTRAINT IF EXISTS stock_kpl_list_pkey;
ALTER TABLE stock_kpl_list ADD PRIMARY KEY (trade_date, ts_code, tag);

-- 新建 BIGSERIAL 序列的权限：public 的默认 ACL 只覆盖表，不覆盖序列。
-- 缺这两条时，应用用户 quant_prod 插入 stock_top_list / macro_eco_cal 等
-- 带自增 id 的表会报「对于序列 xxx 权限不够」。
ALTER DEFAULT PRIVILEGES IN SCHEMA public
    GRANT USAGE, SELECT ON SEQUENCES TO quant_prod, quant_dev;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO quant_prod, quant_dev;

-- ===== END DAILY_DATA_BASE =====
