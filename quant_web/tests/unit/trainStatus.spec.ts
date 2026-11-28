/** 训练状态归一函数（T4-5.1.5.4）：纯函数、无 IO，锁住「比率→百分比」「四态」「非空文案」三件事。 */
import { describe, expect, it } from "vitest";

import {
  TRAIN_STATUSES,
  normalizeErrorMessage,
  normalizeProgressPercent,
  normalizeTrainStatus,
} from "@/utils/train-status";

describe("normalizeProgressPercent（AC-1~AC-3）", () => {
  it("0~1 比率 → 四舍五入的百分比", () => {
    expect(normalizeProgressPercent(0.62)).toBe(62);
    expect(normalizeProgressPercent(0)).toBe(0);
    expect(normalizeProgressPercent(1)).toBe(100);
    expect(normalizeProgressPercent(0.005)).toBe(1); // 0.5% → 1（Math.round）
  });

  it("越界被钳制到 0~100（脏值不穿透到进度条）", () => {
    expect(normalizeProgressPercent(1.5)).toBe(100);
    expect(normalizeProgressPercent(99)).toBe(100);
    expect(normalizeProgressPercent(-0.3)).toBe(0);
    expect(normalizeProgressPercent(-99)).toBe(0);
  });

  it("非数值/非有限值 → 0（不抛错）", () => {
    for (const raw of [null, undefined, "abc", "", {}, [], Number.NaN, Infinity, -Infinity]) {
      expect(normalizeProgressPercent(raw)).toBe(0);
    }
  });

  it("字符串数字不被静默解析（契约是 number）", () => {
    expect(normalizeProgressPercent("0.5")).toBe(0);
  });
});

describe("normalizeTrainStatus（AC-4）", () => {
  it("四态原样返回", () => {
    for (const s of TRAIN_STATUSES) expect(normalizeTrainStatus(s)).toBe(s);
  });

  it("去空格 + 小写后仍可识别", () => {
    expect(normalizeTrainStatus(" completed ")).toBe("completed");
    expect(normalizeTrainStatus("COMPLETED")).toBe("completed");
    expect(normalizeTrainStatus("FaIlEd")).toBe("failed");
  });

  it("缺失/陌生值 → unknown", () => {
    for (const raw of [null, undefined, "", "   ", "weird", "success", 1, {}, []]) {
      expect(normalizeTrainStatus(raw)).toBe("unknown");
    }
  });
});

describe("normalizeErrorMessage（AC-5）", () => {
  it("有效文案保留（去掉首尾空格）", () => {
    expect(normalizeErrorMessage("模型崩了", "训练失败")).toBe("模型崩了");
    expect(normalizeErrorMessage("  显存不足  ", "训练失败")).toBe("显存不足");
  });

  it("空白/非字符串 → 回落默认文案", () => {
    for (const raw of [null, undefined, "", "   ", "\n\t", 123, {}, []]) {
      expect(normalizeErrorMessage(raw, "训练失败")).toBe("训练失败");
    }
  });
});
