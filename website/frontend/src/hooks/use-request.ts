import { useEffect, useReducer, useState } from "react";

type OnError = (error: unknown) => void;

// Each request belongs to a single mounted view. Only the transport may cache a public response.
export function useRequest<T>(load: () => Promise<T>, onError?: OnError) {
  const [data, setData] = useState<T>();
  const [state, setState] = useState<"loading" | "ready" | "failed">("loading");
  const [revision, refresh] = useReducer((value: number) => value + 1, 0);
  useEffect(() => {
    let current = true;
    setState("loading");
    load().then((result) => {
      if (!current) return;
      setData(result);
      setState("ready");
    }).catch((error) => {
      if (!current) return;
      setState("failed");
      onError?.(error);
    });
    return () => { current = false; };
  }, [load, onError, revision]);

  return { data, setData, refresh, loading: state === "loading", failed: state === "failed" };
}
