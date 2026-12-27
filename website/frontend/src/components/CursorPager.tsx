import { useCallback, useState } from "react";
import { useRequest } from "../hooks/use-request";

export function usePages<T extends { next_cursor: string | null }>(
  load: (cursor: string) => Promise<T>, onError?: (error: unknown) => void,
) {
  const [path, setPath] = useState([""]);
  const cursor = path.at(-1) ?? "";
  const result = useRequest(useCallback(() => load(cursor), [load, cursor]), onError);
  const next = result.failed ? null : result.data?.next_cursor;
  function navigate(nextPath: string[]) {
    // A refresh can retain this page. A different query or cursor must never show its rows.
    result.setData(undefined);
    setPath(nextPath);
    if (nextPath.at(-1) === cursor) result.refresh();
  }
  const navigation = {
    cursor, next, loading: result.loading,
    first: () => navigate([""]),
    previous: () => navigate(path.slice(0, -1)),
    advance: () => next && navigate([...path, next]),
  };
  return { ...result, navigation };
}

const layouts = { board: "lb-links", reviews: "admin-actions", catalog: "admin-actions admin-pagination" };

export default function CursorPager({ navigation, busy, layout }: {
  navigation: ReturnType<typeof usePages>["navigation"]; busy?: boolean; layout: keyof typeof layouts;
}) {
  const { cursor, next, first, previous, advance, loading } = navigation;
  if (!cursor && !next) return null;
  const button = layout === "board" ? "chip" : "btn btn-ghost";
  const reviews = layout === "reviews";
  return (
    <div className={layouts[layout]}>
      <button className={button} type="button" disabled={!cursor || loading || busy}
        onClick={reviews ? first : previous}>{reviews ? "回到第一页" : "上一页"}</button>
      <button className={button} type="button" disabled={!next || loading || busy} onClick={advance}>下一页</button>
    </div>
  );
}
