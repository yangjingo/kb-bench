import { useEffect, useRef, useState } from "react";
import { Database, Download, Plus, Upload } from "lucide-react";
import { Link } from "react-router-dom";
import { adminApi, type DatasetSyncItem, type ManagedDataset } from "../api/auth";
import CursorPager, { usePages } from "./CursorPager";
import { formAction, useAction } from "../hooks/use-action";

type Editor = { mode: "create"; track: string; visibility: ManagedDataset["visibility"] }
  | { mode: "edit"; draft: ManagedDataset };

const statuses = {
  draft: { label: "草稿", tone: "pending" },
  frozen: { label: "已冻结", tone: "ok" },
  retired: { label: "已退役", tone: "s" },
};
const example = JSON.stringify({
  id: "sample-001", question: "一个完整的小时包含多少分钟？", difficulty: "L1", question_type: "short_answer",
  format: "short_answer", golden: { answer: "60" }, rules: { kind: "exact_match" },
});

async function readTasks(file: File) {
  let source: string;
  try {
    source = new TextDecoder("utf-8", { fatal: true }).decode(await file.arrayBuffer());
  } catch {
    throw new Error("无法读取文件，请选择 UTF-8 编码的 JSONL。");
  }
  const tasks: Record<string, unknown>[] = [];
  const ids = new Set<string>();
  for (const [index, line] of source.split(/\r?\n/).entries()) {
    if (!line.trim()) continue;
    let row: Record<string, unknown>;
    try {
      row = JSON.parse(line);
    } catch {
      throw new Error(`第 ${index + 1} 行不是有效的 JSON。`);
    }
    if (!row || typeof row.id !== "string" || !row.id.trim()) throw new Error(`第 ${index + 1} 行缺少题目 ID。`);
    if (ids.has(row.id)) throw new Error(`第 ${index + 1} 行包含重复的题目 ID。`);
    ids.add(row.id);
    tasks.push(row);
  }
  if (!tasks.length) throw new Error("文件中没有题目。");
  if (tasks.length > 2000) throw new Error("每批最多导入 2000 道题，请拆成多个 JSONL 文件。");
  return tasks;
}

export default function AdminDatasets({ canSync, onError }: { canSync: boolean; onError: (error: unknown) => void }) {
  const pages = usePages(adminApi.datasets, onError);
  const { data, failed, loading, refresh } = pages;
  const catalog = failed ? undefined : data;
  const [syncIssues, setSyncIssues] = useState<DatasetSyncItem[]>([]);
  const panel = useRef<HTMLElement>(null);
  const [selection, setSelection] = useState<Editor>();
  const creating = selection?.mode === "create" ? selection : undefined;
  const draft = selection?.mode === "edit" ? selection.draft : undefined;
  const { busy, act, notice, setNotice } = useAction((error) => {
    // Admin remounts this panel for each account. An old 401 cannot invalidate the new session.
    if (!panel.current) return;
    if (error === null) setSyncIssues([]);
    onError(error);
  }, refresh);
  const editor = useRef<HTMLElement>(null);
  const editorId = creating ? `new:${creating.track}` : draft?.dataset_id;

  useEffect(() => {
    if (editorId) editor.current?.focus();
  }, [editorId]);

  function selectEditor(next?: Editor) {
    setSelection(next);
    setNotice("");
    onError(null);
  }

  function finishEdit(item?: ManagedDataset) {
    setSelection((current) => current !== selection ? current : item && { mode: "edit", draft: item });
  }

  function syncDirectory() {
    void act(async () => {
      const { items } = await adminApi.syncDatasets();
      const issues = items.filter((item) => item.status === "error");
      const imported = items.filter((item) => item.status === "imported").length;
      setSyncIssues(issues);
      pages.navigation.first();
      return items.length
        ? `目录同步完成，发布 ${imported} 个版本，跳过 ${items.length - imported - issues.length} 个已同步版本，失败 ${issues.length} 个。`
        : "目录中没有发现包含 manifest.json 的题包。";
    });
  }

  const create = formAction((values) => act(async () => {
    const item = await adminApi.createDataset({
      track: String(values.get("track")).trim(),
      version: String(values.get("version")).trim(),
      source_revision: String(values.get("source")).trim(),
      visibility: values.get("visibility") === "public" ? "public" : "hidden",
    });
    finishEdit({ ...item, task_count: 0 });
    return `已创建草稿 ${item.dataset_id}，可以导入题目。`;
  }));

  const upload = formAction((values, form) => {
    const file = values.get("tasks");
    if (!draft || !(file instanceof File) || !file.size) return onError(new Error("请选择要导入的 JSONL 文件。"));
    void act(async () => {
      const tasks = await readTasks(file);
      if (!panel.current) return;
      const result = await adminApi.importDataset(draft.dataset_id, tasks);
      finishEdit({ ...draft, task_count: result.task_count });
      form.reset();
      return `已导入 ${result.imported} 道题。草稿当前有 ${result.task_count} 道题。`;
    });
  });

  function changeStatus(item: ManagedDataset, publish: boolean) {
    const consequence = publish
      ? item.visibility === "public" ? "冻结后公开提供作答输入下载。参考答案与评分规则留在服务端。" : "冻结后只供受控评测，题目和答案保持受限。"
      : "退役后停止接受新计划，历史记录保留。";
    if (!window.confirm(`${publish ? "冻结并发布" : "退役"}「${item.dataset_id}」？${consequence}`)) return;
    void act(async () => {
      await (publish ? adminApi.publishDataset : adminApi.retireDataset)(item.dataset_id);
      if (publish) finishEdit();
      return `已${publish ? "发布" : "退役"} ${item.dataset_id}。`;
    });
  }

  return (
    <section className="admin-panel" aria-labelledby="admin-datasets-title" ref={panel}>
      <div className="admin-panel-head">
        <div>
          <h2 id="admin-datasets-title">评测集</h2>
          <p>在草稿中导入或修订题目。更新已冻结的数据集时，使用同一标识发布新版本。</p>
        </div>
        <button className="btn btn-primary" type="button" disabled={busy}
          onClick={() => selectEditor({ mode: "create", track: "", visibility: "hidden" })}><Plus size={16} aria-hidden="true" />新建评测集</button>
      </div>
      {notice && <p className="admin-notice" role="status">{notice}</p>}
      {syncIssues.length > 0 && (
        <ul className="admin-list admin-error" role="alert">
          {syncIssues.map(({ directory, dataset_id, message }) => (
            <li key={directory}><code>{dataset_id || directory}</code>　{message}</li>
          ))}
        </ul>
      )}
      {creating && (
        <section className="admin-surface admin-dataset-editor" aria-labelledby="dataset-draft-title" tabIndex={-1} ref={editor}>
          <h3 id="dataset-draft-title">新建草稿</h3>
          <form className="admin-form" onSubmit={create} key={`${creating.track}:${creating.visibility}`}>
            <div className="admin-fields">
              <label>评测集标识<input name="track" defaultValue={creating.track} placeholder="example"
                maxLength={60} pattern="[A-Za-z0-9][A-Za-z0-9_.\-]{0,59}" required /></label>
              <label>版本<input name="version" placeholder="2026.12" maxLength={60}
                pattern="[A-Za-z0-9][A-Za-z0-9_.\-]{0,59}" required /></label>
              <label>来源修订<input name="source" placeholder="提交哈希或原始数据版本" maxLength={128} required /></label>
              <label>发布范围<select name="visibility" defaultValue={creating.visibility}>
                <option value="hidden">隐藏 · 受控评测</option>
                <option value="public">公开 · 仅作答输入</option>
              </select></label>
            </div>
            <div className="admin-actions">
              <button className="btn btn-primary" type="submit" disabled={busy}>{busy ? "正在创建" : "创建草稿"}</button>
              <button className="btn btn-ghost" type="button" disabled={busy} onClick={() => selectEditor()}>取消</button>
            </div>
          </form>
        </section>
      )}
      {draft && (
        <section className="admin-surface admin-dataset-editor" aria-labelledby="dataset-upload-title"
          key={draft.dataset_id} tabIndex={-1} ref={editor}>
          <div className="admin-card-heading">
            <h3 id="dataset-upload-title">导入题目</h3>
            <code>{draft.dataset_id}</code>
          </div>
          <p className="admin-muted">每行一个题目，单批最多 2000 条。同一草稿内按题目 ID 新增或更新。</p>
          <form className="admin-form" onSubmit={upload}>
            <label>题目文件<input name="tasks" type="file" accept=".jsonl,.ndjson,application/x-ndjson" required /></label>
            <div className="admin-actions">
              <button className="btn btn-primary" type="submit" disabled={busy}><Upload size={16} aria-hidden="true" />导入 JSONL</button>
              <a className="btn btn-ghost" href={`data:application/x-ndjson,${encodeURIComponent(example + "\n")}`}
                download="evalset-example.jsonl">下载 JSONL 示例</a>
            </div>
          </form>
          <div className="admin-dataset-footer">
            <span className="admin-muted">已导入 {draft.task_count ?? 0} 道题</span>
            <div className="admin-actions">
              <button className="btn btn-ghost" type="button" disabled={busy} onClick={() => selectEditor()}>关闭草稿</button>
              <button className="btn btn-primary" type="button" disabled={busy || !draft.task_count}
                onClick={() => changeStatus(draft, true)}>冻结并发布</button>
            </div>
          </div>
        </section>
      )}
      <div className="admin-surface admin-list-panel" aria-busy={loading}>
        <div className="admin-panel-head admin-list-head">
          <h3>版本目录</h3>
          <div className="admin-actions">
            {canSync && <button className="btn btn-ghost" type="button" disabled={busy || loading}
              onClick={syncDirectory} title="导入服务器 datasets 目录并发布新增版本">同步目录</button>}
            <button className="btn btn-ghost" type="button" disabled={busy || loading} onClick={() => { onError(null); refresh(); }}>刷新版本</button>
          </div>
        </div>
        {loading && !catalog && <p className="admin-empty" role="status">正在加载评测集</p>}
        {!loading && !catalog && <p className="admin-empty">加载失败，可以刷新版本后重试。</p>}
        {catalog?.items.length === 0 && (
          <div className="admin-empty">
            <Database size={22} aria-hidden="true" />
            <strong>当前租户没有自建评测集</strong>
            <p>新建草稿并导入 JSONL 后，即可在这里发布和维护版本。</p>
          </div>
        )}
        <ul className="admin-list">
          {catalog?.items.map((item) => (
            <li className="admin-list-row" key={item.dataset_id}>
              <div className="admin-row-info">
                <div className="admin-card-heading">
                  <strong>{item.dataset_id}</strong>
                  <span className={`pill ${statuses[item.status].tone}`}>{statuses[item.status].label}</span>
                </div>
                <p>{item.builtin ? "内置公开题集" : item.visibility === "public" ? "公开下载" : "隐藏 · 受控评测"} · {item.task_count ?? 0} 道题</p>
                {item.dataset_digest && <code className="admin-muted" title={item.dataset_digest}>SHA-256 {item.dataset_digest.slice(0, 16)}…</code>}
              </div>
              <div className="admin-actions">
                {item.status === "draft" ? (
                  <button className="btn btn-ghost" type="button" disabled={busy || loading}
                    onClick={() => selectEditor({ mode: "edit", draft: item })}>编辑草稿</button>
                ) : (
                  <>
                    {item.visibility === "public" && (
                      <>
                        <Link className="btn btn-ghost" to={`/evalsets?dataset=${encodeURIComponent(item.dataset_id)}`}>
                          查看详情
                        </Link>
                        <a className="btn btn-ghost" download
                          href={`/api/v2/datasets/${encodeURIComponent(item.dataset_id)}/files/${
                            item.submission_kind === "artifact" ? "task.zip" : "evalset.jsonl"
                          }`}>
                          <Download size={15} aria-hidden="true" />{item.submission_kind === "artifact" ? "下载题包" : "下载数据"}
                        </a>
                      </>
                    )}
                    <button className="btn btn-ghost" type="button" disabled={busy}
                      onClick={() => selectEditor({ mode: "create", track: item.track, visibility: item.visibility })}>新建版本</button>
                    {item.status === "frozen" && <button className="btn btn-ghost" type="button" disabled={busy || loading}
                      onClick={() => changeStatus(item, false)}>退役</button>}
                  </>
                )}
              </div>
            </li>
          ))}
        </ul>
        <CursorPager layout="catalog" navigation={pages.navigation} busy={busy} />
      </div>
    </section>
  );
}
