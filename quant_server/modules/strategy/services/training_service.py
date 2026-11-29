# -*- coding: utf-8 -*-
"""
策略训练服务 (v1.0)
===================
将 LightGBM ETF 底部策略的离线训练逻辑从脚本迁移为可调用的服务。
支持通过 API 提交训练任务 → 后台执行 → 保存模型 artifact。

API 端点: POST /api/strategy/train/lgb
"""

import asyncio
import json
import logging
import math
import uuid
from datetime import date, datetime
from pathlib import Path
from typing import Dict, List, Optional, Any, Tuple

import asyncpg
import joblib
import lightgbm as lgb
import numpy as np
import pandas as pd
from sklearn.metrics import roc_auc_score
from sklearn.preprocessing import StandardScaler

logger = logging.getLogger(__name__)

# v3（T4-5）：三分类标签的默认训练参数。正类固定为"高质量底"（class 2），
# 与 label_contract.POSITIVE_CLASS 一致；不再把三分压回二分。
from modules.strategy.services.label_contract import (
    LABEL_SEMANTICS,
    LABEL_TYPE_TERNARY,
    POSITIVE_CLASS,
    build_targets,
    label_distribution,
    label_type_of,
    positive_probability,
)


DEFAULT_MULTICLASS_PARAMS = {
    "objective": "multiclass",
    "num_class": 3,
    "metric": "multi_logloss",
    "boosting_type": "gbdt",
    "num_leaves": 15,
    "max_depth": 4,
    "learning_rate": 0.03,
    "n_estimators": 2000,
    "subsample": 0.7,
    "colsample_bytree": 0.5,
    "reg_alpha": 2.0,
    "reg_lambda": 5.0,
    "min_child_samples": 50,
    "random_state": 42,
    "verbosity": -1,
}

# 模型目录必须是 quant_server/storage/models（策略侧 _find_latest_model 也读这里）
from modules.strategy.services import model_registry

MODEL_DIR = Path(__file__).resolve().parents[3] / "storage" / "models"

# 阈值候选区间（T4-5.1.1：提为常量，日志与循环同源，避免「日志说 31、循环跑 30」的漂移）
# 注意：末项是 0.9000000000000006（np.arange 浮点累积），共 31 项；改它就是改阈值口径。
THRESHOLD_CANDIDATES = np.arange(0.30, 0.90, 0.02)
THRESHOLD_CANDIDATES.setflags(write=False)

#: 三分类的类别数（与 label_contract.POSITIVE_CLASS=2 配套）
NUM_CLASS = 3

#: 宏平均可信所需的单类最少样本数（T4-5.1.3）
#: **test** 中任一类正例低于该值时，OVR 宏平均被小样本类主导，日志与 summary 都标「不可靠」。
#: 判据取 test 而不是 val：宏平均就是在 test 上算的，判据必须与被标注对象同源（评审 F1）。
#: 20 是经验值：低于它时单类 AUC 的抽样方差足以把宏平均拉偏 0.1 以上（T4-5.1 实测 11 例即发生）。
MIN_CLASS_COUNT_FOR_MACRO = 20
# T4-5.1.3.1：宏平均不可靠的两种成因（写进日志与工件，供按因处置）
_MACRO_UNRELIABLE_KINDS = ("sample_size", "class_imbalance")


def _assert_three_classes(model: Any) -> None:
	"""确认模型真的产出 3 类。

	LightGBM 的 `classes_` 是 numpy 数组——**不能用 `or []` 判空**，
	数组的多元素真值判断会抛 `ValueError: truth value ... is ambiguous`，
	真实的分类训练会在落盘前直接崩掉（T4-5 第四轮评审 B3）。
	"""
	classes = getattr(model, "classes_", None)
	if classes is None:
		raise RuntimeError("三分类模型没有 classes_，无法确认类别数")
	try:
		n = len(classes)
	except TypeError:
		raise RuntimeError(f"模型的 classes_ 不可度量: {classes!r}")
	if n != NUM_CLASS:
		raise RuntimeError(
			"三分类训练产出的模型类数不是 3（训练窗口可能缺类）: "
			f"classes={list(classes)}"
		)
	try:
		label_set = {int(c) for c in classes}
	except (TypeError, ValueError):
		raise RuntimeError(f"模型的 classes_ 不是整数标签: {classes!r}")
	if label_set != {0, 1, 2}:
		raise RuntimeError(
			"三分类模型的类别集合不是 {0,1,2}（篡改或标签缺失）: "
			f"classes={sorted(label_set)}"
		)


def _resolve_lgb_params(lgb_params: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """把调用方参数并到三分类默认值上，并硬校验训练目标。

    T4-5：历史上请求只带正则参数，`run` 于是使用二分类默认值，三类标签
    直接让 LightGBM 报错。合并默认值 + 校验集中在这里，便于单测与复用。
    """
    merged = {**DEFAULT_MULTICLASS_PARAMS, **(lgb_params or {})}
    if str(merged.get("objective", "")) != "multiclass" or int(
        merged.get("num_class", 0) or 0
    ) != NUM_CLASS:
        raise ValueError(
            "训练目标必须是三分类（objective=multiclass, num_class=3）；"
            f"收到 objective={merged.get('objective')!r}, "
            f"num_class={merged.get('num_class')!r}"
        )
    return merged


def _binary_auc(y_true: np.ndarray, proba_pos: np.ndarray) -> float:
	"""正类 vs 其余的二值 AUC；只有一类样本时返回 0.0（不制造 nan）。"""
	binary = (np.asarray(y_true) == POSITIVE_CLASS).astype(int)
	if len(np.unique(binary)) < 2:
		return 0.0
	return float(roc_auc_score(binary, proba_pos))


def _test_auc(
	y_true: np.ndarray, proba_full: np.ndarray, proba_pos: np.ndarray
) -> Tuple[float, float]:
	"""测试集两个 AUC：三分类 OVR 宏平均 + 正类 vs 其余。

	sklearn 的 OVR 宏平均要求 y_true 的类别数等于概率列数，2 类测试集直接调用会抛
	ValueError——所以按实际类别数分支：3 类走 OVR，2 类退化为二值 AUC，1 类置 0。
	"""
	y = np.asarray(y_true)
	classes = np.unique(y)
	overall = 0.0
	if len(classes) == NUM_CLASS and proba_full.shape[1] == NUM_CLASS:
		overall = float(
			roc_auc_score(y, proba_full, multi_class="ovr", average="macro")
		)
	return overall, _binary_auc(y, proba_pos)


def _normalize_class_counts(counts: Any) -> Dict[int, int]:
	"""类频归一（T4-5.1.3.1）：键 `int` 化、丢弃 `bool` 值、不可解析的项跳过。

	`_macro_reliability` 与 `_macro_unreliable_kind` 共用这一份实现，避免
	「判可靠」与「判成因」出现口径漂移。
	"""
	normalized: Dict[int, int] = {}
	if hasattr(counts, "items"):
		for raw_key, raw_value in counts.items():
			if isinstance(raw_value, bool):
				continue
			try:
				key = int(raw_key)
				value = int(raw_value)
			except (TypeError, ValueError, OverflowError):
				continue
			normalized[key] = value
	return normalized


def _rare_classes(normalized: Dict[int, int], min_count: int) -> Tuple[int, ...]:
	"""返回三类中计数 `< min_count` 的类别（按类别升序）。

	`_macro_reliability` 与 `_macro_unreliable_kind` **共用本函数**，
	稀类规则只在这里维护一处（T4-5.1.3.1 评审 P2-1）。
	"""
	return tuple(cls for cls in range(NUM_CLASS) if normalized.get(cls, 0) < min_count)


def _macro_reliability(
	counts: Any, *, min_count: int = MIN_CLASS_COUNT_FOR_MACRO
) -> Tuple[bool, Tuple[int, ...]]:
	"""判断 OVR 宏平均在当前 **test** 类频下是否可信（T4-5.1.3）。

	宏平均是三类的算术平均，某一类正例极少时它的单类 AUC 方差极大，
	会主导（通常拉低）宏平均——此时把宏平均当「整体判别力」读是误读。

	返回 `(reliable, rare_classes)`：

	* `reliable=True` 当且仅当三类计数都 `>= min_count`；
	* `rare_classes` 是低于阈值的类别（升序）；
	* 计数缺失 / 非数值 / 键不可解析为 `int` 的类按 `0` 计（保守：宁可标不可靠，也不假装可信）；
	* 负数保留原值，但必然判为稀类（默认阈值下与按 0 计等价；仅 `min_count <= 0` 时会不同）。
	"""
	normalized = _normalize_class_counts(counts)
	rare = _rare_classes(normalized, min_count)
	return (not rare), rare


def _macro_unreliable_kind(
	counts: Any, *, min_count: int = MIN_CLASS_COUNT_FOR_MACRO
) -> Optional[str]:
	"""把「宏平均不可靠」细分为可直接处置的成因（T4-5.1.3.1）。

	两类成因的处置完全不同，混成一句话会误导：

	* `sample_size`：test 总行数 `< NUM_CLASS × min_count`——结构性不可能
	  让每一类都达标，加样本才可能解决；此时逐个点名稀类会把一个结构性问题
	  描述成三个独立问题。
	* `class_imbalance`：总量够，但某一类正例仍偏少——需要采样/合并类/换指标。

	可靠时返回 `None`。归一化（`_normalize_class_counts`）与稀类判定（`_rare_classes`）
	都与 `_macro_reliability` 共用同一实现，改规则只需改一处。
	"""
	normalized = _normalize_class_counts(counts)
	rare = _rare_classes(normalized, min_count)
	if not rare:
		return None
	total = sum(normalized.get(cls, 0) for cls in range(NUM_CLASS))
	if total < NUM_CLASS * min_count:
		return "sample_size"
	return "class_imbalance"


def _clean_class_counts(raw: Any) -> Optional[Dict[int, int]]:
	"""类频清洗（T4-5.1.3）：键 `int` 化、丢弃 `bool` 与不可整数值，**不抛错**。

	`None` 或非映射 → `None`（旧调用方不传、旧工件无此键时保持兼容）。
	"""
	if raw is None or not hasattr(raw, "items"):
		return None
	# 与 _macro_reliability / _macro_unreliable_kind 共用同一归一实现
	return _normalize_class_counts(raw)


def _clean_best_iteration(value: Any) -> Optional[int]:
	"""工件侧二次防御：非整数 / bool / 负数 / 非有限一律记 `None`。"""
	if value is None or isinstance(value, bool):
		return None
	if isinstance(value, float) and not math.isfinite(value):
		return None
	try:
		ivalue = int(value)
	except (TypeError, ValueError, OverflowError):
		return None
	if ivalue <= 0:
		return None
	return ivalue


def log_registry_corrupt(exc: Exception, model_path: Any) -> str:
    """注册表损坏时打一条 ERROR，内含两步人工命令，返回该提示文案（T4-6.4.4）。

    抽成函数是为了**可被用例断言**（AC-11 要求日志给出 `--quarantine` 与 `--record`
    两条命令）。此前文案内联在 `logger.error(...)` 里，改文案不会让任何测试变红
    （T4-6.4.4 评审变异 E 存活）；现在 handler 体只是一次调用，文案有 `caplog` 锁。
    """
    hint = (
        "注册表损坏——工件已落盘，先隔离坏档再补登记：\n"
        "  python quant_server/scripts/ops/model_registry.py --quarantine\n"
        f"  python quant_server/scripts/ops/model_registry.py --record {model_path}"
    )
    logger.error("模型登记被拒绝：%s——%s", exc, hint)
    return hint


def _best_iteration_of(model: Any) -> Optional[int]:
	"""读取模型实际训练的树数（T4-5.1.2）。

	注意 LightGBM 的约定：**未启用早停时 `best_iteration_` 并不缺失，而是等于 0**，
	因此 0 与负数一样视为「没有真实树数」——不写 0、不猜，交给上层回退或记 None。

	LightGBM 早停后会给出 `best_iteration_`（真实树数）；**未启用早停时该属性存在且
	等于 0**（实测 lightgbm 4.x：无早停 `best_iteration_=0, n_estimators_=50`），此时按
	「没有真实树数」处理、退回 `n_estimators_`。两者都取不到、或取到脏值（bool /
	非正数 / 非有限 / 不可转整）时返回 `None` —— 不猜、不写 0，避免把「未知」记成
	「零棵树」，也避免把「50 棵树」记成「0 棵树」。

	纯粹读取，不改模型状态，也不参与任何训练决策。
	"""
	for attr in ("best_iteration_", "n_estimators_"):
		value = getattr(model, attr, None)
		if value is None or isinstance(value, bool):
			continue
		if isinstance(value, float) and not math.isfinite(value):
			continue
		try:
			ivalue = int(value)
		except (TypeError, ValueError, OverflowError):
			continue
		if ivalue <= 0:
			continue
		return ivalue
	return None


def build_training_artifact(
	*,
	model: Any,
	feature_names: List[str],
	scaler_params: Dict[str, List[float]],
	threshold: float,
	label_dist: Optional[Dict[str, Any]] = None,
	num_class: int,
	train_end: str,
	val_end: str,
	auc_val: float,
	auc_test: float,
	auc_test_binary: float,
	logloss_val: float,
	features_n: int,
	n_train: int,
	label_n: int,
	label_x: float,
	label_y: float,
	impute_medians: Optional[Dict[str, float]] = None,
	best_iteration: Optional[int] = None,
	auc_macro_reliable: Optional[bool] = None,
	val_class_counts: Optional[Dict[int, int]] = None,
	test_class_counts: Optional[Dict[int, int]] = None,
	macro_unreliable_kind: Optional[str] = None,
) -> Dict[str, Any]:
	"""组装训练产物（纯函数，便于单测锁定契约）。

	`num_class` 必须是 3：本 REQ 的契约是"训练目标=三分类"，若模型只产出 2 列概率
	说明训练参数被覆盖回二分类，此时直接失败而不是产出语义错乱的工件。

	T5-3.3：`impute_medians` 是**新增**契约键（特征码 → 原始量纲中位数），
	供推理侧复现训练时的填充口径。缺省 `None` → `{}`，保证旧调用方与旧工件兼容
	（旧工件没有该键时，推理侧退回 0.0 填充并提示一次）。

	T4-5.1.2：`metadata["best_iteration"]` 记录实际训练的树数（早停后的真实值），
	缺省 `None` —— 旧调用方、旧工件、未启用早停的模型都安全。

	T4-5.1.3：`metadata["auc_macro_reliable"]` 记录宏平均是否可信，判据是 **test**
	三类的正例数（`test_class_counts`，与宏平均所算集合同源）；`val_class_counts`
	一并留档供对照。三者缺省 `None` —— 旧调用方与旧工件安全。
	"""
	lt = label_type_of(int(num_class))
	if lt != LABEL_TYPE_TERNARY:
		raise RuntimeError(
			f"训练目标要求三分类，但模型输出 {num_class} 列概率（label_type={lt}）"
		)
	dist = label_dist if label_dist is not None else {}
	medians: Dict[str, float] = {}
	for _code, _value in (impute_medians or {}).items():
		try:
			_fv = float(_value)
		except (TypeError, ValueError):
			continue
		if math.isfinite(_fv):
			medians[str(_code)] = _fv
	return {
		"model": model,
		"feature_names": list(feature_names),
		"scaler_params": scaler_params,
		"impute_medians": medians,
		"threshold": float(threshold),
		"label_type": lt,
		"num_class": int(num_class),
		"positive_class": POSITIVE_CLASS,
		"label_semantics": dict(LABEL_SEMANTICS),
		"metadata": {
			"train_end": train_end,
			"val_end": val_end,
			"auc_val": float(auc_val),
			"auc_test": float(auc_test),
			"auc_test_binary": float(auc_test_binary),
			"logloss_val": float(logloss_val),
			"label_distribution": dist,
			"label_type": lt,
			"features_n": int(features_n),
			"impute_filled_n": len(medians),
			"best_iteration": _clean_best_iteration(best_iteration),
			"auc_macro_reliable": (
				None if auc_macro_reliable is None else bool(auc_macro_reliable)
			),
			"val_class_counts": _clean_class_counts(val_class_counts),
			"test_class_counts": _clean_class_counts(test_class_counts),
			# T4-5.1.3.1：不可靠成因（sample_size / class_imbalance / None）
			"macro_unreliable_kind": (
				macro_unreliable_kind
				if macro_unreliable_kind in _MACRO_UNRELIABLE_KINDS
				else None
			),
			"n_train": int(n_train),
			"label_N": label_n,
			"label_X": label_x,
			"label_Y": label_y,
		},
	}



# ── 数据库配置（统一从 shared.config 读取，不再回退 dev 默认值）──
def _default_db_config() -> dict:
    """从应用配置读取 DB 连接（REQ-20261108-db-env-isolation）。"""
    from shared.config.config_manager import config
    db = config.settings.DATABASE
    return {
        "host": db.HOST,
        "port": int(db.PORT),
        "user": db.USER,
        "password": db.password_plain,
        "database": db.NAME,
    }

# ── 默认 ETF 池 ──
DEFAULT_ETF_POOL = [
    "510050.SH", "510300.SH", "510500.SH", "159919.SZ", "510880.SH",
    "512880.SH", "512660.SH", "512690.SH", "512800.SH", "512100.SH",
    "159915.SZ", "159949.SZ", "518880.SH", "513100.SH", "513050.SH",
    "511010.SH", "511260.SH", "510310.SH", "159865.SZ", "159825.SZ",
    "159766.SZ", "159781.SZ", "512170.SH", "159806.SZ", "516510.SH",
    "159840.SZ", "512400.SH",
]


def _split_masks(
    trade_dates: "pd.Series",
    label_end_dates: "pd.Series",
    train_end: date,
    val_end: date,
) -> "Dict[str, pd.Series]":
    """按日期切分并保证标签窗口不跨段（T5-3 / 17 号 §3-2）。

    - train：样本日与标签窗口末日都 <= train_end
    - val：样本日 > train_end 且标签窗口末日 <= val_end
    - test：样本日 > val_end（只评估，不参与训练/早停/标准化，无需限制窗口）
    """
    td = pd.to_datetime(trade_dates).dt.date
    ld = pd.to_datetime(label_end_dates).dt.date
    train = (td <= train_end) & (ld <= train_end)
    val = (td > train_end) & (td <= val_end) & (ld <= val_end)
    test = td > val_end
    return {"train": train, "val": val, "test": test}


def _impute_within_splits(
    frame: "pd.DataFrame",
    masks: "Dict[str, pd.Series]",
    feature_codes: "List[str]",
) -> "Tuple[Dict[str, pd.DataFrame], Dict[str, float]]":
    """逐段前向填充 + 训练段中位数补缺（T5-3 / 17 号 §3-2）。

    原实现 `ffill().bfill()` 在切分**之前**对全量数据双向填充，`bfill` 会用未来值
    回填缺失（训练集因此看到未来），且 `fillna(X.median())` 的中位数含验证/测试集。
    现在：
      1. 每段内部按 `ts_code` 只做 `ffill()`（不 bfill，段与段之间不动），
      2. 中位数只在训练段计算，验证/测试段沿用同一中位数。

    T5-3.3：同时把训练段中位数**返回给调用方**，由训练产物携带到推理侧——
    在此之前线上推理用 0.0 填充缺失，与训练口径不一致（训练/推理分布漂移）。
    返回的中位数字典只保留**有限值**：某特征在训练段全 NaN 时其中位数是 NaN，
    不落该键（保持现有的「不填充」行为）。

    Returns:
        (parts, medians)：`parts` 为三段已填充的帧；`medians` 为
        「特征码 → 原始量纲中位数」，只含有限值。
    """
    parts: Dict[str, pd.DataFrame] = {}
    for name, mask in masks.items():
        part = frame.loc[mask, ["ts_code", "trade_date"] + list(feature_codes)].copy()
        part = part.sort_values(["ts_code", "trade_date"], kind="mergesort")
        part[list(feature_codes)] = part.groupby("ts_code")[list(feature_codes)].ffill()
        parts[name] = part
    if parts["train"].empty:
        # B9：空训练段会让 train_median 成为 NaN、fillna 静默 no-op（特征全 NaN 仍能进模型），
        # 因此在 helper 内 fail-closed，而不是只靠调用方检查。
        raise ValueError("训练段为空，无法计算填充中位数（检查 train_end 与数据区间）")
    train_median = parts["train"][list(feature_codes)].median()
    for name, part in parts.items():
        part[list(feature_codes)] = part[list(feature_codes)].fillna(train_median)
        parts[name] = part
    medians: Dict[str, float] = {}
    for code, value in train_median.items():
        try:
            fv = float(value)
        except (TypeError, ValueError):
            continue
        if math.isfinite(fv):
            medians[str(code)] = fv
    return parts, medians


class TrainingService:
    """LightGBM 策略离线训练服务"""

    def __init__(self, db_config: dict = None):
        self.db_config = db_config or _default_db_config()
        MODEL_DIR.mkdir(parents=True, exist_ok=True)

    async def load_features(
        self, conn: asyncpg.Connection,
        feature_codes: List[str], etf_pool: List[str],
        start: date, end: date,
    ) -> pd.DataFrame:
        """从 factor_data 加载特征矩阵"""
        # 修复 2026-08（A10）：f-string 拼接数组进 SQL 存在注入风险，改参数化数组
        rows = await conn.fetch("""
            SELECT ts_code, trade_date, factor_code, factor_value
            FROM factor_data
            WHERE ts_code = ANY($3::varchar[])
              AND factor_code = ANY($4::varchar[])
              AND trade_date >= $1 AND trade_date <= $2
            ORDER BY ts_code, trade_date
        """, start, end, etf_pool, feature_codes)

        data = {}
        for r in rows:
            key = (r["ts_code"], r["trade_date"])
            if key not in data:
                data[key] = {}
            v = r["factor_value"]
            data[key][r["factor_code"]] = float(v) if v is not None else np.nan

        df = pd.DataFrame.from_dict(data, orient="index")
        df.index = pd.MultiIndex.from_tuples(df.index, names=["ts_code", "trade_date"])
        df = df.reindex(columns=feature_codes)
        return df

    async def load_labels(
        self, conn: asyncpg.Connection,
        etf_pool: List[str], N: int, X: float, Y: float,
        start: date, end: date,
    ) -> pd.DataFrame:
        """从 etf_daily 构造标签 (v2: 三分标签)

        标签定义:
          2 = 高质量底: 未来 N 日内反弹 ≥X% 且最大跌幅 ≥Y（买入体验好，反弹确定性强）
          1 = 低质量底: 未来 N 日内反弹 ≥X% 但最大跌幅 <Y（买在了更低点，扛了深跌才反弹）
          0 = 不是底: 未来 N 日内反弹 <X%（反弹动力不足，不值得参与）
        """
        # 修复 2026-08（A10）：参数化数组
        rows = await conn.fetch("""
            SELECT ts_code, trade_date, high, low, close
            FROM etf_daily
            WHERE ts_code = ANY($3::varchar[])
              AND trade_date >= $1 AND trade_date <= $2
            ORDER BY ts_code, trade_date
        """, start, end, etf_pool)

        df = pd.DataFrame([dict(r) for r in rows])
        for c in ["high", "low", "close"]:
            df[c] = pd.to_numeric(df[c], errors="coerce")

        labels = []
        for ts_code, grp in df.groupby("ts_code"):
            grp = grp.sort_values("trade_date").reset_index(drop=True)
            closes = grp["close"].values
            highs = grp["high"].values
            lows = grp["low"].values
            n = len(grp)
            for i in range(n - N):
                fh = np.max(highs[i + 1 : i + 1 + N])
                fl = np.min(lows[i + 1 : i + 1 + N])
                cur = closes[i]
                mx = (fh - cur) / cur
                mn = (fl - cur) / cur
                # v2: 三分标签
                if mx >= X:
                    target = 2 if mn >= Y else 1  # 高质量底 vs 低质量底（扛了深跌）
                else:
                    target = 0  # 不是底
                labels.append({
                    "ts_code": ts_code,
                    "trade_date": grp["trade_date"].iloc[i],
                    # T5-3（17 号 §3-2）：该样本用到的最后一个未来交易日。
                    # 切分时要求 label_end_date <= 该段截止日，否则标签窗口会跨段读取未来价格。
                    "label_end_date": grp["trade_date"].iloc[i + N],
                    "target": target,
                })

        return pd.DataFrame(labels)

    async def run(
        self,
        feature_set_ids: List[str] = None,
        feature_codes: List[str] = None,
        etf_pool: List[str] = None,
        label_N: int = 10,
        label_X: float = 0.03,
        label_Y: float = -0.05,
        lgb_params: dict = None,
        train_end: date = date(2024, 12, 31),
        val_end: date = date(2025, 6, 30),
        data_start: date = date(2020, 1, 1),
        data_end: date = date(2026, 7, 25),
        progress_callback=None,
        task_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        执行完整训练流程，返回结果摘要。

        Args:
            feature_set_ids: 特征集ID列表（从 feature_sets 表加载 feature_codes）
            feature_codes: 直接指定特征代码（与 feature_set_ids 二选一）
            etf_pool: ETF 列表
            label_N/label_X/label_Y: 标签参数
            lgb_params: LightGBM 参数（None=使用默认值）
            train_end/val_end: 训练/验证集截止日期
            data_start/data_end: 数据日期范围
            progress_callback: callable(step, pct)
            task_id: 训练任务ID（传入时同步更新 model_trainings 表状态）

        Returns:
            Dict: {model_path, auc_val, auc_test, threshold, features_n, ...}
        """
        # 默认 LightGBM 参数（v3: 三分类，正类=高质量底；保留正则化设定）
        # 调用方只传正则参数时也必须走三分类：显式合并默认值，再硬校验目标函数
        # 单点校验在 _resolve_lgb_params 内（合并默认值 + objective/num_class）
        lgb_params = _resolve_lgb_params(lgb_params)
        etf_pool = etf_pool or DEFAULT_ETF_POOL

        # 解析特征代码
        if feature_codes is None and feature_set_ids:
            feature_codes = await self._load_feature_codes(feature_set_ids)
        if not feature_codes:
            raise ValueError("必须指定 feature_set_ids 或 feature_codes")

        conn = await asyncpg.connect(**self.db_config)
        try:
            if task_id:
                await self._update_task(conn, task_id,
                    status="running", progress=0.05, started_at=datetime.now())

            # 1. 加载特征
            if progress_callback:
                progress_callback("loading_features", 0.1)
            logger.info("加载特征: %d codes × %d ETFs", len(feature_codes), len(etf_pool))
            features = await self.load_features(conn, feature_codes, etf_pool, data_start, data_end)
            if task_id:
                await self._update_task(conn, task_id, status="running", progress=0.2)

            # 2. 构造标签
            if progress_callback:
                progress_callback("building_labels", 0.3)
            logger.info("构造标签: N=%d, X=%.0f%%, Y=%.0f%%", label_N, label_X * 100, label_Y * 100)
            labels = await self.load_labels(conn, etf_pool, label_N, label_X, label_Y, data_start, data_end)
            if task_id:
                await self._update_task(conn, task_id, status="running", progress=0.4)

            # 3. 合并
            feats = features.reset_index()
            feats["trade_date"] = pd.to_datetime(feats["trade_date"])
            labels["trade_date"] = pd.to_datetime(labels["trade_date"])
            merged = feats.merge(labels, on=["ts_code", "trade_date"], how="inner")
            # v3（T4-5）：保持三分类，不压回二分——"高质量底"与"低质量底"必须对模型可见
            y = build_targets(merged)
            _dist = label_distribution(y)
            logger.info(
                "合并样本: %d（class0=%d / class1=%d / class2=%d）",
                len(merged), _dist["counts"][0], _dist["counts"][1], _dist["counts"][2],
            )

            # 4. 数据划分（T5-3：先切分，再按段填充，避免任何跨段泄漏）
            if progress_callback:
                progress_callback("splitting_data", 0.5)
            if "label_end_date" not in merged.columns:
                raise ValueError("标签缺少 label_end_date，无法保证窗口不跨段（T5-3）")
            merged = merged.reset_index(drop=True)
            frame = merged[["ts_code", "trade_date"] + list(feature_codes)].copy()
            masks = _split_masks(
                merged["trade_date"], merged["label_end_date"], train_end, val_end
            )
            y_series = pd.Series(np.asarray(y), index=frame.index)
            # 只在「样本日本应属于 train/val」的行里统计被窗口约束剔除的数量
            # （test 段不在统计范围内，否则会把测试集行数混进"剔除"数）。
            _nat = int(merged["label_end_date"].isna().sum())
            if _nat:
                # B8：上游 load_labels 异常会产生 NaT，这些样本三段都不收，必须显式告知。
                logger.warning("标签窗口末日缺失（NaT）%d 行，已从三段中剔除", _nat)
            _td = pd.to_datetime(merged["trade_date"]).dt.date
            _in_span = _td <= val_end
            dropped = int((_in_span & ~masks["train"] & ~masks["val"]).sum())
            parts, impute_medians = _impute_within_splits(frame, masks, feature_codes)
            empty = [name for name, part in parts.items() if part.empty]
            if empty:
                raise ValueError(f"切分后无样本的段: {empty}（检查 train_end/val_end 与数据区间）")
            logger.info(
                "切分: train=%d / val=%d / test=%d（标签窗口跨段剔除 %d 行）",
                len(parts["train"]), len(parts["val"]), len(parts["test"]), dropped,
            )

            def _xy(name):
                part = parts[name]
                xs = part[list(feature_codes)].to_numpy(dtype=float)
                ys = y_series.loc[part.index].to_numpy()
                return xs, ys

            X_tr, y_tr = _xy("train")
            X_va, y_va = _xy("val")
            X_te, y_te = _xy("test")

            # 5. 标准化 + 训练
            if progress_callback:
                progress_callback("training", 0.6)
            if task_id:
                await self._update_task(conn, task_id, status="running", progress=0.55)
            scaler = StandardScaler()
            X_tr_s = scaler.fit_transform(X_tr)
            X_va_s = scaler.transform(X_va)

            model = lgb.LGBMClassifier(**lgb_params)
            model.fit(X_tr_s, y_tr,
                      eval_set=[(X_va_s, y_va)],
                      eval_metric="multi_logloss",
                      callbacks=[lgb.early_stopping(50)])

            # 6. 阈值优化（正类=高质量底，与训练目标同口径）
            proba_va = positive_probability(model.predict_proba(X_va_s))
            baseline = float((y_va == POSITIVE_CLASS).mean())
            best_t, best_score = 0.50, -np.inf
            reachable = 0
            for t in THRESHOLD_CANDIDATES:
                pred = proba_va >= t
                n = int(pred.sum())
                if n > 0:
                    reachable += 1
                    wr = float((y_va[pred] == POSITIVE_CLASS).mean())
                    score = (wr - baseline) * math.log(n + 1)
                    if score > best_score:
                        best_score, best_t = score, float(t)
            n_cand = len(THRESHOLD_CANDIDATES)
            if reachable == 0 and n_cand > 0:
                # T4-5.1.1：全部候选不可达时不得静默回落（实测 val 概率 0.1050~0.1407 全低于下界 0.30）
                logger.warning(
                    "[阈值扫描] 全部候选阈值不可达：候选 %d 个（%.2f~%.2f），val 正类概率区间 "
                    "[%.6f, %.6f]（基线 %.4f），threshold 回落 %.2f ——val 口径下不会产生信号",
                    n_cand,
                    float(THRESHOLD_CANDIDATES[0]),
                    float(THRESHOLD_CANDIDATES[-1]),
                    float(np.min(proba_va)),
                    float(np.max(proba_va)),
                    baseline,
                    float(best_t),
                )

            # 7. 测试集评估
            if progress_callback:
                progress_callback("evaluating", 0.9)
            if task_id:
                await self._update_task(conn, task_id, status="running", progress=0.8)
            X_te_s = scaler.transform(X_te)
            proba_te_full = model.predict_proba(X_te_s)
            proba_te = positive_probability(proba_te_full)
            pred_te = proba_te >= best_t
            n_te = int(pred_te.sum())
            wr_te = float((y_te[pred_te] == POSITIVE_CLASS).mean()) if n_te > 0 else 0.0
            # 三分类 OVR 宏平均 AUC + 二值化 AUC（正类 vs 其余），见 _test_auc
            auc_te, auc_te_binary = _test_auc(y_te, proba_te_full, proba_te)
            # T4-5.1.3：宏平均是否可信由 **test** 的类频决定——宏平均算在 test 上，
            # 判据必须与被标注对象同源（评审 F1）；val 计数只作对照留档。
            val_counts = dict(label_distribution(y_va)["counts"])
            test_counts = dict(label_distribution(y_te)["counts"])
            # 显式传模块常量：这样 monkeypatch 常量时判据与文案一起变（评审二轮 F6）。
            auc_macro_reliable, rare_classes = _macro_reliability(
                test_counts, min_count=MIN_CLASS_COUNT_FOR_MACRO
            )
            macro_kind = _macro_unreliable_kind(
                test_counts, min_count=MIN_CLASS_COUNT_FOR_MACRO
            )
            _macro_note = ""
            if macro_kind == "sample_size":
                # T4-5.1.3.1：样本量结构性不足时只报总量，不逐个点名稀类
                _normalized_te = _normalize_class_counts(test_counts)
                _total_te = sum(_normalized_te.get(c, 0) for c in range(NUM_CLASS))
                _macro_note = (
                    f"（宏平均不可靠：test 仅 {_total_te} 行 "
                    f"< {NUM_CLASS}×{MIN_CLASS_COUNT_FOR_MACRO}，样本量不足）"
                )
            elif macro_kind == "class_imbalance":
                _detail = "、".join(
                    f"class{c} 仅 {test_counts.get(c, 0)} 例" for c in rare_classes
                )
                _macro_note = (
                    f"（宏平均不可靠：test 中 {_detail} "
                    f"< {MIN_CLASS_COUNT_FOR_MACRO}）"
                )
            logger.info(
                "测试集: AUC(ovr-macro)=%.4f / AUC(class2)=%.4f, "
                "signals=%d, win_rate=%.1f%%%s",
                auc_te, auc_te_binary, n_te, wr_te * 100, _macro_note,
            )

            # 8. 保存
            _assert_three_classes(model)
            today = date.today().strftime("%Y%m%d")
            model_path = MODEL_DIR / f"etf_bottom_v3_{today}.joblib"
            logloss_val = float(
                model.best_score_["valid_0"]["multi_logloss"]
            ) if model.best_score_ else 0.0
            best_iteration = _best_iteration_of(model)
            logger.info(
                "模型复杂度: best_iteration=%s / n_estimators=%s / n_train=%d",
                best_iteration,
                getattr(model, "n_estimators_", None),
                len(X_tr),
            )
            artifact = build_training_artifact(
                model=model,
                feature_names=feature_codes,
                scaler_params={"mu": scaler.mean_.tolist(), "sigma": scaler.scale_.tolist()},
                impute_medians=impute_medians,
                threshold=float(best_t),
                label_dist=_dist,
                num_class=int(proba_te_full.shape[1]),
                train_end=str(train_end),
                val_end=str(val_end),
                auc_val=_binary_auc(y_va, proba_va),
                auc_test=float(auc_te),
                auc_test_binary=float(auc_te_binary),
                logloss_val=logloss_val,
                features_n=len(feature_codes),
                n_train=len(X_tr),
                label_n=label_N,
                label_x=label_X,
                label_y=label_Y,
                best_iteration=best_iteration,
                auc_macro_reliable=auc_macro_reliable,
                val_class_counts=val_counts,
                test_class_counts=test_counts,
                macro_unreliable_kind=macro_kind,
            )
            joblib.dump(artifact, model_path)
            # T4-6：登记工件（登记 ≠ 审批；审批用 scripts/ops/model_registry.py approve）
            try:
                _entry = model_registry.record(
                    model_path,
                    {
                        "label_type": artifact.get("label_type"),
                        "num_class": artifact.get("num_class"),
                        "positive_class": artifact.get("positive_class"),
                        "auc_val": artifact["metadata"].get("auc_val"),
                        "auc_test": float(auc_te),
                        "threshold": float(best_t),
                        "train_end": str(train_end),
                        "val_end": str(val_end),
                        # T4-5.1.4：登记载荷带上模型复杂度，便于按 best_iteration 筛工件
                        "best_iteration": best_iteration,
                    },
                )
                logger.info("模型已登记: id=%s file=%s", _entry["id"], model_path.name)
            except model_registry.RegistryLockTimeout as _lock_exc:
                # T4-6.4：撞锁是可自愈的时序问题（另一进程正在写注册表），不是数据/代码
                # 缺陷——降为 WARNING，并给出可直接复制的补登记命令（工件已落盘，不能丢）。
                logger.warning(
                    "模型登记跳过：另一进程正在写入注册表（%s）——工件已落盘，稍后可用 "
                    "`python quant_server/scripts/ops/model_registry.py --record %s` 补登记",
                    _lock_exc,
                    model_path,
                )
            except model_registry.RegistryCorrupt as _corrupt_exc:
                # T4-6.4.4：注册表存在但读不出来 → 写入被拒（否则整表覆盖丢 history）。
                # 这是**数据问题**不是时序问题，必须让人看到下一步命令，故用 ERROR。
                log_registry_corrupt(_corrupt_exc, model_path)
            except Exception as _reg_exc:  # 登记失败不应丢掉已落盘的工件
                logger.error("模型登记失败（工件已落盘，需手工 record）: %s", _reg_exc)
            if progress_callback:
                progress_callback("done", 1.0)

            summary = {
                "model_path": str(model_path),
                "auc_val": artifact["metadata"]["auc_val"],
                "logloss_val": artifact["metadata"]["logloss_val"],
                "auc_test": float(auc_te),
                "auc_test_binary": float(auc_te_binary),
                "label_distribution": _dist,
                "label_type": artifact["label_type"],
                "threshold": float(best_t),
                "best_iteration": best_iteration,
                "auc_macro_reliable": auc_macro_reliable,
                "val_class_counts": val_counts,
                "test_class_counts": test_counts,
                "macro_unreliable_kind": macro_kind,
                "macro_unreliable_classes": list(rare_classes),
                "features_n": len(feature_codes),
                "n_samples": len(merged),
                # T4-5.1.5：训练段行数（与日志 n_train 同源），供结果页区分
                # “合并后总行数”与“真正参与训练的行数”
                "n_train": len(X_tr),
                "test_signals": int(n_te),
                "test_win_rate": float(wr_te),
                "feature_importance": dict(zip(
                    feature_codes,
                    model.feature_importances_.tolist() if hasattr(model, "feature_importances_") else [],
                )),
            }
            if task_id:
                await self._update_task(conn, task_id,
                    status="completed", progress=1.0,
                    result=summary, model_path=str(model_path),
                    auc_val=summary["auc_val"], auc_test=summary["auc_test"],
                    threshold=summary["threshold"], n_samples=summary["n_samples"],
                    test_signals=summary["test_signals"], test_win_rate=summary["test_win_rate"],
                    feature_importance=summary["feature_importance"],
                    completed_at=datetime.now())
            return summary
        except Exception as e:
            if task_id:
                try:
                    await self._update_task(conn, task_id, status="failed", error_message=str(e))
                except Exception:
                    logger.warning("更新训练任务失败状态出错: %s", task_id, exc_info=True)
            raise
        finally:
            await conn.close()

    async def _update_task(self, conn: asyncpg.Connection, task_id: str, **fields: Any) -> None:
        """更新 model_trainings 任务状态（task_id 定位，dict/list 值自动序列化为 JSONB）"""
        if not fields:
            return
        keys = list(fields.keys())
        values = []
        for k in keys:
            v = fields[k]
            if isinstance(v, (dict, list)):
                v = json.dumps(v, ensure_ascii=False)
            values.append(v)
        set_sql = ", ".join(f"{k} = ${i + 2}" for i, k in enumerate(keys))
        await conn.execute(
            f"UPDATE model_trainings SET {set_sql}, updated_at = now() WHERE task_id = $1",
            task_id, *values,
        )

    async def _load_feature_codes(self, feature_set_ids: List[str]) -> List[str]:
        """从 feature_sets 表加载特征代码"""
        conn = await asyncpg.connect(**self.db_config)
        try:
            rows = await conn.fetch(
                "SELECT feature_columns FROM feature_sets WHERE id::text = ANY($1)",
                feature_set_ids,
            )
            codes = []
            for r in rows:
                cols = r["feature_columns"]
                if isinstance(cols, list):
                    codes.extend(cols)
            return list(dict.fromkeys(codes))  # dedup, preserve order
        finally:
            await conn.close()
