import { useEffect, useRef, useState } from "react";
import { API_BASE_URL, apiRequest } from "../../lib/api";
import { useToast } from "../common/Toast";

const path = id => `/api/v1/support-access/tickets/${encodeURIComponent(id)}/attachments`;
const extensions = ".pdf,.png,.jpg,.jpeg,.webp,.txt";
const size = bytes => bytes < 1024 ? bytes + " B" : (bytes / 1024).toFixed(1) + " KB";

const getFileType = item => {
  if (item.file_type || item.contentType || item.type) {
    const parts = (item.file_type || item.contentType || item.type).split('/');
    return parts[parts.length - 1].toUpperCase();
  }
  if (item.filename) {
    const ext = item.filename.split('.').pop();
    if (ext && ext !== item.filename) return ext.toUpperCase();
  }
  return "DOCUMENT";
};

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
  const [itemToRemove, setItemToRemove] = useState(null);
  const [removing, setRemoving] = useState(false);
  const { showToast } = useToast();

  useEffect(() => {
    let active = true;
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

  useEffect(() => {
    if (!itemToRemove) return;
    const handleKeyDown = (e) => {
      if (e.key === "Escape" && !removing) {
        setItemToRemove(null);
      }
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [itemToRemove, removing]);

  async function confirmRemove() {
    if (!itemToRemove || removing) return;
    setRemoving(true);
    try {
      await apiRequest(path(id) + "/" + encodeURIComponent(itemToRemove.id), { method: "DELETE" });
      setItems(current => current.filter(f => f.id !== itemToRemove.id));
      showToast("Attachment removed successfully.", "success");
      setItemToRemove(null);
    } catch (err) {
      setError(err.message);
      showToast(err.message || "Failed to remove attachment.", "error");
    } finally {
      setRemoving(false);
    }
  }

  return <section className="space-y-3 pt-2 border-t border-[#577877]/15 text-xs font-poppins">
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
      <button type="button" className="text-[#185A4D] underline" onClick={() => setItemToRemove(item)}>Remove</button>
    </div>)}

    {/* Custom Enterprise-Grade Confirmation Modal */}
    {itemToRemove && (
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="modal-title"
        className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 backdrop-blur-xs p-4"
        onClick={() => { if (!removing) setItemToRemove(null); }}
      >
        <div
          className="bg-white rounded-2xl shadow-xl max-w-md w-full p-6 font-poppins border border-zinc-200"
          onClick={e => e.stopPropagation()}
        >
          <div className="flex items-start gap-4">
            <div className="size-12 rounded-full bg-red-50 text-red-600 flex items-center justify-center shrink-0">
              <svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                <path d="M3 6h18"/>
                <path d="M19 6v14c0 1-1 2-2 2H7c-1 0-2-1-2-2V6"/>
                <path d="M8 6V4c0-1 1-2 2-2h4c1 0 2 1 2 2v2"/>
                <line x1="10" y1="11" x2="10" y2="17"/>
                <line x1="14" y1="11" x2="14" y2="17"/>
              </svg>
            </div>
            <div className="flex-1 space-y-1">
              <h3 id="modal-title" className="text-base font-bold text-zinc-900">
                Remove attachment?
              </h3>
              <p className="text-xs text-zinc-600">
                Are you sure you want to remove <span className="font-semibold text-zinc-900">{itemToRemove.filename}</span>?
              </p>
              <div className="pt-2 pb-1 text-[11px] text-zinc-500 space-y-0.5 bg-zinc-50 p-2.5 rounded-xl border border-zinc-200">
                <div><span className="font-medium text-zinc-700">File Type:</span> {getFileType(itemToRemove)}</div>
                <div><span className="font-medium text-zinc-700">File Size:</span> {size(itemToRemove.size)}</div>
              </div>
              <p className="text-[11px] text-red-600 font-medium pt-1">
                This action cannot be undone.
              </p>
            </div>
          </div>

          <div className="mt-6 flex items-center justify-end gap-3">
            <button
              type="button"
              disabled={removing}
              onClick={() => setItemToRemove(null)}
              className="px-4 py-2.5 rounded-xl border border-zinc-300 text-zinc-700 hover:bg-zinc-50 text-xs font-medium transition-colors"
            >
              Cancel
            </button>
            <button
              type="button"
              disabled={removing}
              onClick={confirmRemove}
              className="px-4 py-2.5 rounded-xl bg-red-600 hover:bg-red-700 text-white text-xs font-semibold shadow-sm transition-all flex items-center gap-2"
            >
              {removing && <span className="size-3.5 rounded-full border-2 border-white border-t-transparent animate-spin"></span>}
              <span>{removing ? "Removing..." : "Remove Attachment"}</span>
            </button>
          </div>
        </div>
      </div>
    )}
  </section>;
}
