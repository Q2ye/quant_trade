/** 用假接口驱动训练页完成态，断言/回归模型复杂度指标（T4-5.1.5）。 */
import { mount, flushPromises } from "@vue/test-utils";
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";

const pushSpy = vi.fn();
vi.mock("vue-router", () => ({ useRouter: () => ({ push: pushSpy }) }));

const trainLgbModel = vi.fn();
const getTrainStatus = vi.fn();
vi.mock("@/api/strategy", () => ({
  default: {
    trainLgbModel: (...args: unknown[]) => trainLgbModel(...args),
    getTrainStatus: (...args: unknown[]) => getTrainStatus(...args),
  },
}));

/** naive-ui 桩：按钮转发 click，其余只渲染插槽，避免依赖真实组件。 */
vi.mock("naive-ui", () => {
  const plain = (name: string) => ({
    name,
    inheritAttrs: false,
    template: `<div class="${name}"><slot /><slot name="trigger" /></div>`,
  });
  return {
    NButton: {
      name: "NButton",
      inheritAttrs: false,
      props: ["block", "loading", "type"],
      template: `<button @click="$emit('click')"><slot /></button>`,
    },
    NInputNumber: {
      name: "NInputNumber",
      inheritAttrs: false,
      props: ["value", "min", "max", "step", "size"],
      template: "<input />",
    },
    NSelect: plain("NSelect"),
    NCard: plain("NCard"),
    NResult: plain("NResult"),
    NTag: plain("NTag"),
    NText: plain("NText"),
    NSkeleton: plain("NSkeleton"),
    NAlert: plain("NAlert"),
    NSpace: plain("NSpace"),
    NTooltip: plain("NTooltip"),
    NEmpty: plain("NEmpty"),
    NProgress: {
      name: "NProgress",
      inheritAttrs: false,
      props: ["percentage"],
      template: "<div />",
    },
  };
});

import ModelTraining from "@/views/StrategyCenter/Build/ModelTraining.vue";

const STUBS = { FeatureSetSelector: { template: "<div />" } };
// `<n-empty>` 在页面里靠 `main.ts` 的全局注册；测试里显式注册一份，避免运行时解析失败
const GLOBAL_COMPONENTS = { NEmpty: { template: "<div />" } };

type Wrapper = ReturnType<typeof mount>;

function mountPage(): Wrapper {
  return mount(ModelTraining, {
    global: { stubs: STUBS, components: GLOBAL_COMPONENTS },
  });
}

function progressPercentage(wrapper: Wrapper): number | undefined {
  const bar = wrapper.findComponent({ name: "NProgress" });
  return bar.exists() ? (bar.props("percentage") as number | undefined) : undefined;
}

function errorText(wrapper: Wrapper): string {
  const alert = wrapper.find(".NAlert");
  return alert.exists() ? alert.text() : "";
}

function metricValue(wrapper: Wrapper, label: string): string {
  const metrics = wrapper.findAll(".metric");
  for (const m of metrics) {
    if (m.find(".metric-label").text() === label) {
      return m.find(".metric-value").text();
    }
  }
  const have = metrics.map((m) => m.find(".metric-label").text()).join(",");
  throw new Error(`未找到指标：${label}（现有：${have}）`);
}

async function runToCompleted(status: Record<string, unknown>): Promise<Wrapper> {
  const wrapper = mountPage();
  // T4-5.1.5.2：api 层已把 axios 包装解掉（契约见 TrainStatus / TrainStartResponse），mock 必须照契约返回
  trainLgbModel.mockResolvedValueOnce({ task_id: "t-1" });
  getTrainStatus.mockResolvedValue({ ...status });

  await wrapper.find("button").trigger("click");
  await flushPromises();
  await vi.advanceTimersByTimeAsync(2000);
  await flushPromises();
  return wrapper;
}

const FULL_RESULT = {
  auc_test: 0.8426,
  threshold: 0.5,
  test_win_rate: 0.5,
  test_signals: 4,
  features_n: 42,
  n_samples: 825,
  best_iteration: 8,
  n_train: 125,
  n_estimators: 2000,
  model_path: "models/x.joblib",
  feature_importance: {},
};

beforeEach(() => {
  vi.useFakeTimers();
  trainLgbModel.mockReset();
  getTrainStatus.mockReset();
});

afterEach(() => {
  vi.useRealTimers();
});

describe("ModelTraining 结果页（T4-5.1.5）", () => {
  it("完成态渲染树数与训练样本，并回归既有 6 个指标", async () => {
    const wrapper = await runToCompleted({ status: "completed", result: FULL_RESULT });

    expect(metricValue(wrapper, "树数")).toBe("8");
    expect(metricValue(wrapper, "训练样本")).toBe("125");
    expect(metricValue(wrapper, "AUC")).toBe("0.8426");
    expect(metricValue(wrapper, "最佳阈值")).toBe("0.50");
    expect(metricValue(wrapper, "胜率")).toBe("50.0%");
    expect(metricValue(wrapper, "测试信号数")).toBe("4");
    expect(metricValue(wrapper, "特征数")).toBe("42");
    expect(metricValue(wrapper, "样本数")).toBe("825");
  });

  it("best_iteration=0 时不再回退 n_estimators（后端已回退，前端单源）", async () => {
    // T4-5.1.5.1：后端 `_best_iteration_of` 已把 0 回退成 n_estimators_，
    // 所以 summary 里不会出现 best_iteration=0；即便人为响应带 n_estimators，也不得采用。
    const wrapper = await runToCompleted({
      status: "completed",
      result: { ...FULL_RESULT, best_iteration: 0, n_estimators: 500 },
    });
    expect(metricValue(wrapper, "树数")).toBe("-");
  });

  it("best_iteration 是非数字（字符串）时不渲染为树数", async () => {
    // T4-5.1.5.1 评审 F4：类型守卫 `typeof bi === "number"` 必须有用例守护，
    // 否则放宽成 Number(bi) 也能全绿（M9 变异存活）。
    const wrapper = await runToCompleted({
      status: "completed",
      result: { ...FULL_RESULT, best_iteration: "8" },
    });
    expect(metricValue(wrapper, "树数")).toBe("-");
  });

  it("best_iteration 缺失时显示 -（响应仍带 n_estimators 也不用）", async () => {
    const result: Record<string, unknown> = { ...FULL_RESULT };
    delete result.best_iteration;
    const wrapper = await runToCompleted({ status: "completed", result });
    expect(result.n_estimators).toBe(2000);
    expect(metricValue(wrapper, "树数")).toBe("-");
  });

  it("result 存在但缺 n_train 时仅训练样本显示 -（旧工件形态）", async () => {
    const result: Record<string, unknown> = { ...FULL_RESULT };
    delete result.n_train;
    const wrapper = await runToCompleted({ status: "completed", result });
    expect(metricValue(wrapper, "训练样本")).toBe("-");
    expect(metricValue(wrapper, "树数")).toBe("8");
    expect(metricValue(wrapper, "样本数")).toBe("825");
  });

  it("旧任务无 result 时 7 个摘要字段全部渲染 -（兜底为 null 而非 0）", async () => {
    // 二轮建议 1：只锁 features_n 不够——其余 6 个若被改回 `?? 0`，旧任务会由 `-` 变 `0`
    const wrapper = await runToCompleted({ status: "completed" });
    for (const label of ["AUC", "最佳阈值", "胜率", "测试信号数", "特征数", "样本数", "训练样本"]) {
      expect(metricValue(wrapper, label)).toBe("-");
    }
  });

  it("progress 越界（1.5）时进度条钳制到 100，不出现 150", async () => {
    // T4-5.1.5.4 AC-6：归一函数钳制的页面级证据
    const wrapper = await runToCompleted({ status: "running", progress: 1.5 });
    expect(progressPercentage(wrapper)).toBe(100);
  });

  it("failed 时保留后端错误文案，不回落到通用提示", async () => {
    // 评审 F1：把 normalizeErrorMessage(d.error_message, …) 改成 (undefined, …) 时此例必须红
    const wrapper = await runToCompleted({ status: "failed", error_message: "显存不足" });
    expect(errorText(wrapper)).toContain("显存不足");
    expect(errorText(wrapper)).not.toContain("训练失败");
    expect(progressPercentage(wrapper)).toBeUndefined();
    wrapper.unmount();
  });

  it("failed 且文案为空白时回落到通用提示", async () => {
    const wrapper = await runToCompleted({ status: "failed", error_message: "   " });
    expect(errorText(wrapper)).toContain("训练失败");
    wrapper.unmount();
  });

  it("训练中进度按真实比率渲染（非边界值，防止模板硬编码 100）", async () => {
    // 评审 F1/F2：把 :percentage 写死成 100 时此例必须红
    const wrapper = await runToCompleted({ status: "running", progress: 0.62 });
    expect(progressPercentage(wrapper)).toBe(62);
    wrapper.unmount();
  });

  it("陌生状态是对象时文案不出现 [object Object]", async () => {
    // 评审 F3：String(rawStatus) 会把对象拼成 [object Object] 或空括号
    const wrapper = await runToCompleted({ status: { weird: true }, progress: 0.1 });
    const text2 = errorText(wrapper);
    expect(text2).toContain("训练状态异常");
    expect(text2).not.toContain("[object Object]");
    expect(text2).not.toContain("（）");
    wrapper.unmount();
  });

  it("status 缺失时停止轮询并给出可读原因（不再永久轮询）", async () => {
    // T4-5.1.5.4 AC-7：原实现用 `d.status || "running"` 显示、却用原值判断分支 → 永不停止
    const wrapper = await runToCompleted({ status: null, progress: 0.2 });
    // 转失败后训练态结束：进度条卸载、改由 error alert 承载原因
    expect(progressPercentage(wrapper)).toBeUndefined();
    expect(errorText(wrapper)).toContain("训练状态缺失");
    const callsAfterFirstPoll = getTrainStatus.mock.calls.length;
    await vi.advanceTimersByTimeAsync(6000);
    await flushPromises();
    expect(getTrainStatus.mock.calls.length).toBe(callsAfterFirstPoll); // 轮询已停
  });

  it("status 大写（COMPLETED）仍走完成分支，而不是继续轮询", async () => {
    // T4-5.1.5.4 AC-8：大小写归一后仍识别为 completed
    const wrapper = await runToCompleted({ status: "COMPLETED", result: FULL_RESULT });
    expect(metricValue(wrapper, "树数")).toBe("8");
    const callsAfterFirstPoll = getTrainStatus.mock.calls.length;
    await vi.advanceTimersByTimeAsync(6000);
    await flushPromises();
    expect(getTrainStatus.mock.calls.length).toBe(callsAfterFirstPoll);
  });

  it("旧任务 result 缺失时两个指标都显示 -（兜底对象含键）", async () => {
    const wrapper = await runToCompleted({
      status: "completed",
      auc_test: 0.7,
      threshold: 0.4,
      test_signals: 1,
      n_samples: 300,
    });
    expect(metricValue(wrapper, "树数")).toBe("-");
    expect(metricValue(wrapper, "训练样本")).toBe("-");
    expect(metricValue(wrapper, "样本数")).toBe("300");
    // 旧任务顶层从不返回 features_n（后端 router 无此键）→ 必须仍显示 "-"，不能变 0
    expect(metricValue(wrapper, "特征数")).toBe("-");
  });
});
