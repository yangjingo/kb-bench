import { useState, type FormEvent } from "react";

export function formAction(handle: (data: FormData, form: HTMLFormElement) => void) {
  return (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    handle(new FormData(event.currentTarget), event.currentTarget);
  };
}

export function useAction(onError: (error: unknown) => void, after?: () => void) {
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");

  async function act(operation: () => Promise<void | string>) {
    if (busy) return;
    setBusy(true);
    setNotice("");
    onError(null);
    try {
      const message = await operation();
      if (message) setNotice(message);
      after?.();
    } catch (error) {
      onError(error);
    } finally {
      setBusy(false);
    }
  }

  return { act, busy, notice, setNotice };
}
