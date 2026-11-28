/**
 * T4-5.1.5.2：锁住「api 层解包」契约（评审 F5）。
 *
 * 页面级 spec 用 `vi.mock("@/api/strategy")` 把整个模块替换掉，因此**永远跑不到**
 * `getTrainStatus` 里的 `.then((res: any) => res.data ?? res)`；一旦这行被删回 `{ data }`，
 * 页面 spec 仍会绿。这里直接 mock `@/utils/request`，让真实 api 函数跑起来。
 */
import { beforeEach, describe, expect, it, vi } from "vitest";

const get = vi.fn();
const post = vi.fn();

vi.mock("@/utils/request", () => ({
  default: {
    get: (...args: unknown[]) => get(...args),
    post: (...args: unknown[]) => post(...args),
  },
}));

vi.mock("@/utils/responseHandler", () => ({
  handleResponse: (res: unknown) => res,
}));

import strategyAPI from "@/api/strategy";

describe("strategyAPI 训练接口解包契约（T4-5.1.5.2）", () => {
  beforeEach(() => {
    get.mockReset();
    post.mockReset();
  });

  it("getTrainStatus 把 { data } 包装拆掉，返回顶层即 status", async () => {
    get.mockResolvedValue({ data: { task_id: "t-1", status: "completed", result: { auc_test: 0.5 } } });

    const res = await strategyAPI.getTrainStatus("t-1");

    expect(get).toHaveBeenCalledWith("/quantTrade/strategy/train/lgb/t-1");
    expect(res.status).toBe("completed");
    expect((res as unknown as Record<string, unknown>).data).toBeUndefined();
  });

  it("getTrainStatus 遇到已经是裸对象的响应时原样返回", async () => {
    get.mockResolvedValue({ task_id: "t-2", status: "running" });

    const res = await strategyAPI.getTrainStatus("t-2");

    expect(res.status).toBe("running");
    expect(res.task_id).toBe("t-2");
  });

  it("trainLgbModel 原样返回 handleResponse 结果，由调用方按契约取 task_id", async () => {
    post.mockResolvedValue({ data: { task_id: "t-3" } });

    const res = (await strategyAPI.trainLgbModel({})) as { data?: { task_id?: string }; task_id?: string };

    const taskId = res.data?.task_id ?? res.task_id;
    expect(post).toHaveBeenCalledWith("/quantTrade/strategy/train/lgb", {});
    expect(taskId).toBe("t-3");
  });
});
