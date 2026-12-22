import { useEffect, useRef, useState } from "react";
import { API_BASE_URL, apiRequest } from "../../lib/api";

const path = id => `/api/v1/support-access/tickets/${encodeURIComponent(id)}/attachments`;
const extensions = ".pdf,.png,.jpg,.jpeg,.webp,.txt";
const size = bytes => bytes < 1024 ? bytes + " B" : (bytes / 1024).toFixed(1) + " KB";

function upload(id, file, report) {
  return new Promise((resolve, reject) => {
    const request = new XMLHttpRequest();
    request.open("POST", API_BASE_URL + path(id));
    request.withCredentials = true;
    request.responseType = "json";
    request.upload.onprogress = event => {
      if (event.lengthComputable) report(Math.round(event.loaded * 100 / event.total));
    };
    request.onerror = () => reject(new Error("Upload failed. Check your connection."));
    request.onload = () => {
      if (request.status === 200 && request.response?.id) resolve(request.response);
      else reject(new Error(request.response?.detail || "Upload failed. Please retry."));
    };
    const body = new FormData();
    body.append("file", file);
    request.send(body);
  });
}

export function useTicketFiles() {
  const [files, setFiles] = useState([]);
  const [progress, setProgress] = useState("");
  const [error, setError] = useState("");
  function reset() {
    setFiles([]);
    setError("");
  }
  async function send(id, onSuccess) {
    const failures = [];
    for (const file of files) {
      const report = percent => setProgress(`${file.name} — ${percent}%`);
      report(0);
      try {
        const saved = await upload(id, file, report);
        onSuccess?.(saved);
        setFiles(current => current.filter(f => f !== file));
      } catch (err) {
        failures.push(file.name + ": " + err.message);
      }
    }
    setProgress("");
    setError(failures.join(" "));
    return failures.join(" ");
  }
  return { files, setFiles, progress, error, setError, reset, send };
}

export function FilePicker({ state, disabled }) {
  const { files, setFiles, progress, error, setError } = state;
  function select(event) {
    const errors = [];
    const valid = Array.from(event.target.files).filter(file => {
      if (!/\.(pdf|png|jpe?g|webp|txt)$/i.test(file.name))
        errors.push(file.name + ": Unsupported format. Choose PDF, PNG, JPG, JPEG, WEBP or TXT.");
      else if (file.size > 10 * 1024 * 1024)
        errors.push(file.name + ": File exceeds the 10 MB limit.");
      else return true;
      return false;
    });
    setFiles(current => [...current, ...valid]);
    setError(errors.join(" "));
    event.target.value = "";
  }
  return <div className="space-y-1.5 text-xs text-[#162623]">
    <label className="block font-semibold">
      Attachments (PDF, PNG, JPG, JPEG, WEBP, TXT · 10 MB per file)
      <input type="file" multiple accept={extensions} disabled={disabled || !!progress}
        onChange={select} className="block w-full mt-1 cursor-pointer" />
    </label>
    {files.map((file, index) => <div key={index} className="break-all">
      {file.name} ({size(file.size)}){" "}
      <button type="button" disabled={disabled || !!progress} className="text-[#185A4D] underline"
        onClick={() => setFiles(files.filter(f => f !== file))}>Remove</button>
    </div>)}
    {progress && <p role="status">{progress}</p>}
    {error && <p role="alert" className="text-red-700 break-all">{error}</p>}
  </div>;
}

export default function TicketFiles({ id }) {
  const state = useTicketFiles();
  const [items, setItems] = useState([]);
  const [loading, setLoading] = useState(true);
  const [attempt, setAttempt] = useState(0);
  const pending = useRef(null);
  const [error, setError] = useState("");
  useEffect(() => {
    let active = true;
    // Share only the in-flight request across Strict Mode effect replays.
    if (pending.current?.id !== id) {
      pending.current = { id, request: apiRequest(path(id)) };
    }
    const current = pending.current;
    current.request.then(data => {
      if (active) setItems(data);
    }).catch(err => {
      if (active) setError(err.message === "Not Found"
        ? "The attachment service is unavailable on this server."
        : err.message);
    }).finally(() => {
      if (pending.current === current) pending.current = null;
      if (active) setLoading(false);
    });
    return () => { active = false; };
  }, [id, attempt]);
  async function remove(item) {
    if (!window.confirm("Remove " + item.filename + "?")) return;
    try {
      await apiRequest(path(id) + "/" + encodeURIComponent(item.id), { method: "DELETE" });
      setItems(current => current.filter(f => f.id !== item.id));
    } catch (err) {
      setError(err.message);
    }
  }
  return <section className="space-y-3 pt-2 border-t border-[#577877]/15 text-xs">
    <FilePicker state={state} disabled={loading || !!error} />
    {!!state.files.length && <button type="button" disabled={!!state.progress || loading || !!error}
      className="bg-[#185A4D] text-white px-5 py-2 rounded-xl text-xs font-semibold"
      onClick={() => state.send(id, saved => setItems(current => [...current, saved]))}>
      Upload attachments
    </button>}
    {error && <p role="alert" className="text-red-700">{error}{" "}
      <button type="button" className="underline" onClick={() => {
        setLoading(true);
        setError("");
        setAttempt(value => value + 1);
      }}>Retry loading attachments</button>
    </p>}
    {items.map(item => <div key={item.id} className="break-all">
      {item.filename} ({size(item.size)}){" "}
      <a className="text-[#185A4D] underline" download href={API_BASE_URL + path(id) + "/" + encodeURIComponent(item.id)}>Download</a>{" "}
      <button type="button" className="text-[#185A4D] underline" onClick={() => remove(item)}>Remove</button>
    </div>)}
  </section>;
}
