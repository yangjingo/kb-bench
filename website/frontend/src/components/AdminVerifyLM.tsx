import { Select } from "@base-ui/react/select";
import { ChevronDown } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";
import { adminApi, type VerifyLMSettings } from "../api/auth";

const CHECK_TIMEOUT_SECONDS = 45;

async function runCheck(draft: Parameters<typeof adminApi.checkVerifyLM>[0]) {
  const started = performance.now();
  const controller = new AbortController();
  const timer = window.setTimeout(() => controller.abort(), CHECK_TIMEOUT_SECONDS * 1000);
  console.info("[Verify LM] Trial started");
  try {
    await adminApi.checkVerifyLM(draft, controller.signal);
    console.info("[Verify LM] Trial passed", { durationMs: Math.round(performance.now() - started) });
  } catch (error) {
    console.warn(controller.signal.aborted ? "[Verify LM] Trial timed out" : "[Verify LM] Trial failed",
      { durationMs: Math.round(performance.now() - started) });
    if (controller.signal.aborted) {
      throw new Error(`已等待 ${CHECK_TIMEOUT_SECONDS} 秒，试跑尚未返回。请查看容器日志确认本次结果。`);
    }
    throw error;
  } finally {
    window.clearTimeout(timer);
  }
}

export default function AdminVerifyLM({ onError }: { onError: (error: unknown) => void }) {
  const [settings, setSettings] = useState<VerifyLMSettings>();
  const [refresh, setRefresh] = useState(0);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState<"models" | "check" | "save" | null>(null);
  const [models, setModels] = useState<string[] | null>(null);
  const [model, setModel] = useState("");
  const [notice, setNotice] = useState("");
  const [elapsed, setElapsed] = useState(0);
  const selected = models?.includes(model) ? model : "";

  useEffect(() => {
    let active = true;
    setLoading(true);
    setSettings(undefined);
    setModels(null);
    adminApi.verifyLM().then(async (data) => {
      if (!active) return;
      setSettings(data);
      setModel(data.model);
      setLoading(false);
      if (!data.base_url || !data.has_api_key) return;
      setBusy("models");
      const { revision, base_url, auth_scheme } = data;
      const { items } = await adminApi.verifyLMModels({ revision, base_url, auth_scheme });
      if (active) setModels(items);
    })
      .catch((error) => { if (active) onError(error); })
      .finally(() => { if (active) { setLoading(false); setBusy(null); } });
    return () => { active = false; };
  }, [refresh, onError]);

  useEffect(() => {
    if (busy !== "check") return;
    const started = performance.now();
    const timer = window.setInterval(() => setElapsed(Math.floor((performance.now() - started) / 1000)), 1000);
    return () => window.clearInterval(timer);
  }, [busy]);

  function gatewayChanged() {
    setNotice("");
    setModels(null);
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!settings || busy) return;
    const button = (event.nativeEvent as SubmitEvent).submitter;
    const action = button instanceof HTMLButtonElement && (button.value === "save" || button.value === "check")
      ? button.value : "models";
    if (action !== "models" && !selected) return;
    const fields = new FormData(event.currentTarget);
    const connection = {
      revision: settings.revision,
      base_url: String(fields.get("base_url")).trim(),
      auth_scheme: String(fields.get("auth_scheme")).trim(),
      api_key: String(fields.get("api_key")).trim() || undefined,
    };
    setNotice("");
    onError(null);
    setBusy(action);
    try {
      if (action === "models") {
        setModels(null);
        const { items } = await adminApi.verifyLMModels(connection);
        setModels(items);
      } else if (action === "check") {
        setElapsed(0);
        await runCheck({ ...connection, model: selected });
        setNotice("试跑通过，裁判正确判定了两份样例。");
      } else {
        setSettings(await adminApi.saveVerifyLM({ ...connection, model: selected }));
        setNotice("已保存，新请求会使用这份配置。");
      }
    } catch (error) {
      onError(error);
    } finally {
      setBusy(null);
    }
  }

  return (
    <section className="admin-surface admin-password" aria-labelledby="verify-lm-title">
      <div className="admin-panel-head">
        <h2 id="verify-lm-title">Verify LM</h2>
        <button type="button" className="btn btn-ghost" disabled={loading || !!busy} onClick={() => {
          onError(null); setNotice(""); setRefresh((value) => value + 1);
        }}>重新读取</button>
      </div>
      {loading && <p role="status">正在读取配置</p>}
      {notice && <p className="admin-notice" role="status">{notice}</p>}
      {settings && (
        <form key={settings.revision} className="admin-form verify-lm-form" onSubmit={submit}>
          <label>网关基础地址<input name="base_url" type="url" placeholder="https://gateway.example.org/v1"
            defaultValue={settings.base_url} maxLength={2048} onChange={gatewayChanged} disabled={!!busy} required /></label>
          <label>认证方式<input name="auth_scheme" defaultValue={settings.auth_scheme} maxLength={32}
            onChange={gatewayChanged} disabled={!!busy} required /></label>
          <label>API Key<input name="api_key" type="password" autoComplete="new-password" maxLength={4096}
            placeholder={settings.has_api_key ? "已设置，留空保留" : "输入网关密钥"}
            onChange={gatewayChanged} disabled={!!busy} required={!settings.has_api_key} /></label>
          <button className="btn btn-ghost" type="submit" value="models" disabled={!!busy}>
            {busy === "models" ? "正在读取模型" : "读取模型列表"}
          </button>
          <div className="verify-lm-model">
            <Select.Root value={selected || null} disabled={!!busy || !models?.length} onValueChange={(value) => {
              setNotice(""); setModel(value ?? "");
            }}>
              <Select.Label>裁判模型</Select.Label>
              <Select.Trigger className="verify-lm-model-trigger" title={selected || undefined}>
                <Select.Value className="verify-lm-model-value"
                  placeholder={models === null ? "请先读取模型列表" : models.length ? "请选择模型" : "网关未返回可选模型"} />
                <ChevronDown size={16} aria-hidden="true" />
              </Select.Trigger>
              <Select.Portal>
                <Select.Positioner className="verify-lm-model-positioner" align="start" sideOffset={4}
                  collisionPadding={8} alignItemWithTrigger={false}>
                  <Select.Popup className="verify-lm-model-popup">
                    {models?.map((id) => (
                      <Select.Item className="verify-lm-model-option" key={id} value={id}>
                        <Select.ItemText>{id}</Select.ItemText>
                      </Select.Item>
                    ))}
                  </Select.Popup>
                </Select.Positioner>
              </Select.Portal>
            </Select.Root>
          </div>
          {models && settings.model && !models.includes(settings.model) && (
            <p className="admin-muted">已保存的模型 {settings.model} 未出现在当前列表中。</p>
          )}
          <p className="admin-muted">更换网关地址时需重新填写密钥。先处理完旧计划的评分任务，再切换网关或裁判模型。</p>
          <div className="admin-actions">
            <button className="btn btn-primary" type="submit" value="save" disabled={!!busy || !selected}>
              {busy === "save" ? "正在保存" : "保存配置"}
            </button>
            <button className="btn btn-ghost" type="submit" value="check" disabled={!!busy || !selected}>
              {busy === "check" ? `正在试跑（${elapsed} 秒）` : "试跑两份样例"}
            </button>
          </div>
        </form>
      )}
    </section>
  );
}
