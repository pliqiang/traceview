import { useCallback, useState } from "react";

import { readFlag, writeFlag } from "@/lib/memory";

/**
 * 一个会记住的布尔界面开关。
 *
 * ★ 写 `localStorage` 的时机是**点击时**而不是 effect 里：effect 依赖数组稍有
 *   变动就会把"默认值"再写一遍，把用户上次的选择冲掉。点击是唯一真正表达了
 *   意图的时刻。
 *
 * ★ 读取只在首次渲染发生（`useState` 惰性初始化）：窗口在本次会话里被改动，
 *   不该因为某个无关的重渲染又读回旧值。
 */
export function useFlag(key: string, fallback: boolean): [boolean, (v: boolean) => void, () => void] {
  const [on, setOn] = useState(() => readFlag(key, fallback));

  const set = useCallback(
    (v: boolean) => {
      setOn(v);
      writeFlag(key, v);
    },
    [key],
  );

  const toggle = useCallback(() => {
    setOn((prev) => {
      writeFlag(key, !prev);
      return !prev;
    });
  }, [key]);

  return [on, set, toggle];
}
