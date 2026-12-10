import { useCallback, useEffect, useRef, useState } from "react";

export function usePublicData<T>(load: () => Promise<T>) {
  const [data, setData] = useState<T | null>(null);
  const [failed, setFailed] = useState(false);
  const active = useRef(false);
  const refresh = useCallback(async () => {
    setFailed(false);
    try {
      const result = await load();
      if (active.current) setData(result);
    } catch {
      if (active.current) setFailed(true);
    }
  }, [load]);

  useEffect(() => {
    active.current = true;
    void refresh();
    return () => { active.current = false; };
  }, [refresh]);

  return { data, failed, refresh };
}
