// quant_web/src/types/api/events.ts
// 策略管理API类型定义
import { ApiResponse, PaginatedResponse, PaginationParams } from "./common";
import { BacktestResult, StrategyPerformance } from "./api-shared";

/**
 * 创建策略请求参数
 */
export interface CreateStrategyRequest {
  name: string; // 策略名称
  description: string; // 策略描述
  code: string; // 策略代码
  parameters: Record<string, any>; // 策略参数
  category?: string; // 策略分类
  tags?: string[]; // 策略标签
}

/**
 * 更新策略请求参数
 */
export interface UpdateStrategyRequest {
  name?: string; // 策略名称
  description?: string; // 策略描述
  code?: string; // 策略代码
  parameters?: Record<string, any>; // 策略参数
  category?: string; // 策略分类
  tags?: string[]; // 策略标签
}

/**
 * 回测请求参数
 */
export interface BacktestRequest {
  strategyId: string; // 策略ID
  startDate: string; // 开始日期
  endDate: string; // 结束日期
  initialCapital: number; // 初始资金
  commission: number; // 手续费率
  slippage: number; // 滑点
  universe?: string[]; // 股票池
  parameters?: Record<string, any>; // 回测参数覆盖
}

/**
 * 策略查询参数
 */
export interface StrategyQueryParams extends PaginationParams {
  name?: string; // 策略名称模糊查询
  category?: string; // 策略分类筛选
  status?: string; // 策略状态筛选
  tags?: string[]; // 标签筛选
}

/**
 * 策略运行参数
 */
export interface RunStrategyRequest {
  strategyId: string; // 策略ID
  initialCapital?: number; // 初始资金
  parameters?: Record<string, any>; // 运行参数
}

/**
 * 策略停止参数
 */
export interface StopStrategyRequest {
  strategyId: string; // 策略ID
  reason?: string; // 停止原因
}

/**
 * 策略状态信息
 */
export interface StrategyStatusInfo {
  strategyId: string; // 策略ID
  status: "running" | "stopped" | "error"; // 运行状态
  startedAt?: string; // 启动时间
  stoppedAt?: string; // 停止时间
  errorMessage?: string; // 错误信息
  performance?: StrategyPerformance; // 实时绩效
}

/**
 * 策略信号信息
 */
export interface StrategySignal {
  strategyId: string; // 策略ID
  timestamp: string; // 信号时间
  symbol: string; // 标的代码
  signalType: "buy" | "sell" | "hold"; // 信号类型
  price: number; // 信号价格
  strength: number; // 信号强度
  reason: string; // 信号原因
}

// 实体类型（从entities导入或本地定义）
export interface Strategy {
  id: string;
  name: string;
  description: string;
  code: string;
  parameters: Record<string, any>;
  category: string;
  tags: string[];
  status: string;
  createdAt: string;
  updatedAt: string;
  createdBy: string;
}

export interface EquityPoint {
  date: string;
  equity: number;
  return: number;
}

export interface BacktestTrade {
  timestamp: string;
  symbol: string;
  direction: "buy" | "sell";
  price: number;
  volume: number;
  commission: number;
}

export interface BacktestPosition {
  date: string;
  symbol: string;
  volume: number;
  costPrice: number;
  marketValue: number;
}

// 响应类型定义
export interface StrategyListResponse extends PaginatedResponse<Strategy> {}

/**
 * 训练结果摘要（后端 `TrainingService.run()` 的 summary，共 19 键；结果页消费其中 10 个）。
 *
 * 索引签名**故意不写**：一旦允许任意键，`result.value?.n_estimators` 这类不存在字段就又能在类型层蒙混过关
 * （T4-5.1.5.1 删掉的正是这个死分支；04 的变异 M3 实测「加索引签名 → 注入不报错」）。
 * 后端 summary 还有 auc_val / logloss_val / label_type / label_distribution / auc_macro_reliable /
 * val_class_counts / test_class_counts / macro_unreliable_classes / auc_test_binary 等诊断字段，
 * 前端**不展示就不声明**；将来要展示时先在此显式加字段。
 * 键集由 `quant_server/tests/modules/test_strategy/test_training_summary_n_train.py` 锁定，
 * 另有交叉断言保证本接口的字段名 ⊆ summary 键集（防「声明了但后端不返回」）。
 */
export interface TrainResult {
  // 新任务必有这些字段；旧任务（result 缺键）拿到 null —— 模板用 `?? "-"` 渲染成 `-`
  auc_test: number | null; // OVR 宏平均 AUC（类频不均衡时参考 auc_macro_reliable）
  threshold: number | null; // 阈值扫描选点；全部候选不可达时后端回落 0.5
  test_win_rate: number | null; // 小数比例（0.5 = 50%）
  test_signals: number | null;
  features_n: number | null;
  n_samples: number | null; // 合并后总行数（含验证/测试段）
  model_path: string | null;
  best_iteration?: number | null; // 早停后真实树数；未启用早停时后端回退成 n_estimators_
  n_train?: number | null; // 训练段行数（T4-5.1.5 起写入；旧任务无此键）
  feature_importance?: Record<string, number>;
}

/**
 * 训练任务状态（`GET /quantTrade/strategy/train/lgb/{task_id}`）。
 *
 * 不用索引签名：`strategy_router.py` 的顶层键是固定的（task_id/status/progress/result/model_path/
 * 以及旧任务平铺的摘要字段），索引签名会让 `probeStatus.results`（拼错）这类错误静默通过
 * （评审 F4 实测）。要兼容新字段请在下面显式添加。
 */
export interface TrainStatus {
  task_id: string;
  /**
   * 训练状态（后端只写 running/completed/failed，pending 为建表默认值）。
   * 类型按契约声明为非空联合；运行时空值/陌生值由 `normalizeTrainStatus` 防御性收口
   * （见 `src/utils/train-status.ts`），不因此把类型放宽成 `string`。
   */
  status: "pending" | "running" | "completed" | "failed";
  progress?: number | null; // 0~1（后端可能给 null）
  model_path?: string | null; // 后端该列可空
  error_message?: string | null;
  result?: TrainResult | null;
  // 旧任务把摘要字段平铺在顶层（无 result 包装），结果页用它兜底渲染
  auc_val?: number | null;
  auc_test?: number | null;
  threshold?: number | null;
  n_samples?: number | null;
  test_signals?: number | null;
  test_win_rate?: number | null;
  feature_importance?: Record<string, number> | null;
  created_at?: string | null;
}

/** 提交训练的响应 */
export interface TrainStartResponse {
  task_id: string;
  status?: string;
}

export interface StrategyDetailResponse extends ApiResponse<Strategy> {}
export interface BacktestResponse extends ApiResponse<BacktestResult> {}
export interface StrategyStatusResponse extends ApiResponse<StrategyStatusInfo> {}
export interface StrategySignalResponse extends ApiResponse<StrategySignal[]> {}
export interface StrategyPerformanceResponse extends ApiResponse<StrategyPerformance> {}
