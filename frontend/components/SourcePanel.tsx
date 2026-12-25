"use client";
import { useEffect, useState } from "react";
import { api, apiBlob } from "../lib/api";

// Shows the source file next to the editable draft. For the draft's own source it highlights the paragraph the
// focused block came from. Other case files can be picked from the list (PDFs open in the browser's viewer).
export default function SourcePanel({ info, caseInfo, focusSrc }: { info: any; caseInfo: any; focusSrc?: string }) {
  const [versionId, setVersionId] = useState<string | null>(null);
  const [data, setData] = useState<any>(null);
  const [pdfUrl, setPdfUrl] = useState<string | null>(null);
  const [err, setErr] = useState("");
  const files: any[] = caseInfo?.tree?.files || [];

  useEffect(() => { if (info?.document?.source_version_id && !versionId) setVersionId(info.document.source_version_id); }, [info]);
  useEffect(() => {
    if (!versionId) return;
    setData(null); setPdfUrl(null); setErr("");
    api(`/api/file-versions/${versionId}/text`).then(setData).catch((e) => setErr(e.message));
  }, [versionId]);
  useEffect(() => () => { if (pdfUrl) URL.revokeObjectURL(pdfUrl); }, [pdfUrl]);
  useEffect(() => { if (focusSrc && data) document.getElementById("src-" + focusSrc)?.scrollIntoView({ block: "nearest", behavior: "smooth" }); }, [focusSrc, data]);

  const showPdf = async () => { try { const b = await apiBlob(`/api/file-versions/${versionId}/preview`); setPdfUrl(URL.createObjectURL(b)); } catch (e: any) { setErr(e.message); } };
  const isOwn = versionId === info?.document?.source_version_id;

  return (
    <div>
      <select aria-label="Source file shown" value={versionId || ""} onChange={(e) => setVersionId(e.target.value)}>
        {files.map((f) => f.versions.map((v: any) => <option key={v.id} value={v.id}>{f.name} - version {v.version_no}{v.id === info?.document?.source_version_id ? " (this draft's source)" : ""}</option>))}
      </select>
      {err && <div className="banner danger small">{err}</div>}
      {data?.badge && <div className="chip badge">{data.badge}</div>}
      {data && !data.available && <p>Source unavailable.</p>}
      {data?.mime === "application/pdf" && !pdfUrl && <button className="ghost small" onClick={showPdf}>Open PDF preview</button>}
      {pdfUrl && <iframe className="pdf" src={pdfUrl} title="PDF preview" />}
      {data?.available && !pdfUrl && (
        <div className="source">
          {data.blocks.map((b: any, i: number) => (
            <div key={b.id} id={"src-" + b.id} className={"sblock t-" + b.type + (isOwn && focusSrc === b.id ? " hl" : "")}>
              <span className="small">¶{i}</span> <span dangerouslySetInnerHTML={{ __html: b.markup }} />
            </div>
          ))}
        </div>
      )}
      <p className="small">Originals are stored encrypted and never changed. Word files are shown as extracted text; PDFs open in the viewer.</p>
    </div>
  );
}
