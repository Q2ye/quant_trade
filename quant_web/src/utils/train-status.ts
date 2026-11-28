/**
 * 训练状态归一（T4-5.1.5.4）
 *
 * 后端契约：`GET /quantTrade/strategy/train/lgb/{task_id}` 返回
 *   - `status`：`pending` / `running` / `completed` / `failed`
 *   - `progress`：**0~1 比率**（`model_trainings.progress FLOAT DEFAULT 0.0`，可空）
 *   - `error_message`：`TEXT`，可空
 *
 * 注意 `status` 在 DB 层是 `NOT NULL DEFAULT 'pending'`（见 `docs/sql/create_table.sql`
 * 与 `business_models.py`），空值只可能来自契约外脏数据；`progress` / `error_message`
 * 才真的可空。三者一律按「可能带脏值」收口成
 * 「0~100 整数百分比 / 四态或 unknown / 非空文案」，让调用点不再各写一套 `?? 0`、`||`。
 *
 * 全部为纯函数：无 IO、无时间依赖、无全局状态，不抛错。
 */

export const TRAIN_STATUSES = ["pending", "running", "completed", "failed"] as const;
export type KnownTrainStatus = (typeof TRAIN_STATUSES)[number];
/** 只认四态；缺失或无法识别一律 `unknown`（由调用点决定怎么处理，通常是停轮询 + 报错）。 */
export type NormalizedTrainStatus = KnownTrainStatus | "unknown";

const STATUS_SET: ReadonlySet<string> = new Set<string>(TRAIN_STATUSES);

/** 0~1 比率 → 0~100 整数百分比；钳制上下界，非有限值/非数值 → 0。 */
export function normalizeProgressPercent(raw: unknown): number {
  if (typeof raw !== "number" || !Number.isFinite(raw)) return 0;
  const ratio = Math.min(1, Math.max(0, raw));
  return Math.round(ratio * 100);
}

/** 去空格 + 小写后匹配四态；其余（null/undefined/空串/陌生值）→ `unknown`。 */
export function normalizeTrainStatus(raw: unknown): NormalizedTrainStatus {
  const text = typeof raw === "string" ? raw.trim().toLowerCase() : "";
  return STATUS_SET.has(text) ? (text as KnownTrainStatus) : "unknown";
}

/** 去空格后非空的字符串才采用，否则回落 `fallback`（保证界面不会显示空白错误）。 */
export function normalizeErrorMessage(raw: unknown, fallback: string): string {
  const text = typeof raw === "string" ? raw.trim() : "";
  return text.length > 0 ? text : fallback;
}
