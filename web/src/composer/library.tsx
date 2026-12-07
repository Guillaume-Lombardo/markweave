"use client";

import Link from "next/link";
import { type FormEvent, useCallback, useEffect, useState } from "react";
import { formatBytes } from "../format";
import { Button, Alert, FilePick } from "../../components/primitives";
import { saveTemplateDownload } from "../admin/operations";
import { ApiError } from "../api/transport";
import type { EffectiveUser } from "../auth/controller";
import {
  LIBRARY_ACCEPT,
  LibraryApi,
  type LibraryDocument,
  type LibraryExcerpt,
  type LibrarySearchHit,
  type LibraryVersion,
  readLibraryDownload,
} from "./library-api";

const defaultApi = new LibraryApi();

function errorMessage(reason: unknown, expire: () => void): string {
  if (reason instanceof ApiError) {
    if (reason.status === 401) {
      expire();
      return "Your session ended. Please sign in again.";
    }
    if (reason.status === 403 || reason.status === 404)
      return "This library document is no longer available to you.";
    if (reason.status === 409 || reason.status === 412)
      return "This library document changed. Review the latest version before retrying.";
    return reason.message;
  }
  return "The reference library is unavailable. Try again.";
}

export function LibraryWorkspace({
  api = defaultApi,
  expire,
  user,
  save = saveTemplateDownload,
}: {
  api?: LibraryApi;
  expire: () => void;
  user: EffectiveUser;
  save?: typeof saveTemplateDownload;
}) {
  const [documents, setDocuments] = useState<LibraryDocument[]>([]);
  const [filter, setFilter] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [title, setTitle] = useState("");
  const [uploadKey, setUploadKey] = useState(0);
  const [query, setQuery] = useState("");
  const [hits, setHits] = useState<LibrarySearchHit[] | null>(null);
  const [excerpt, setExcerpt] = useState<LibraryExcerpt | null>(null);
  const [selected, setSelected] = useState<LibraryDocument | null>(null);
  const [versions, setVersions] = useState<LibraryVersion[]>([]);
  const [replacement, setReplacement] = useState<File | null>(null);
  const [grantUser, setGrantUser] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  const run = useCallback(
    async (action: () => Promise<void>, success = "") => {
      setBusy(true);
      setError("");
      setNotice("");
      try {
        await action();
        if (success) setNotice(success);
      } catch (reason) {
        setError(errorMessage(reason, expire));
      } finally {
        setBusy(false);
      }
    },
    [expire],
  );

  const refresh = useCallback(
    async (current = filter) => {
      const listed = await api.list(current);
      setDocuments(listed);
      return listed;
    },
    [api, filter],
  );

  useEffect(() => {
    const controller = new AbortController();
    api
      .list("", 0, controller.signal)
      .then(setDocuments)
      .catch((reason: unknown) => {
        if (!controller.signal.aborted) setError(errorMessage(reason, expire));
      });
    return () => controller.abort();
  }, [api, expire]);

  async function open(document: LibraryDocument) {
    setSelected(document);
    setVersions(await api.versions(document.id));
  }

  async function reopen(document: LibraryDocument) {
    const listed = await refresh();
    const current = listed.find((item) => item.id === document.id) ?? document;
    await open(current);
  }

  function upload(event: FormEvent) {
    event.preventDefault();
    if (!file) return;
    void run(async () => {
      const created = await api.upload(file, title);
      setFile(null);
      setTitle("");
      setUploadKey((value) => value + 1);
      await reopen(created);
    }, "Library document uploaded.");
  }

  function search(event: FormEvent) {
    event.preventDefault();
    void run(async () => {
      setExcerpt(null);
      setHits(await api.search(query.trim()));
    });
  }

  const owned = selected?.owner_id === user.id;

  return (
    <div className="space-y-6">
      <nav aria-label="Composer breadcrumb">
        <Link className="text-accent underline" href="/composer">
          Composer
        </Link>
        {" / Library"}
      </nav>
      <div>
        <h1>Reference library</h1>
        <p>
          Keep private source documents that a model step may cite. Documents
          are private until you share them with a named account, and a citation
          never grants access by itself.
        </p>
      </div>
      {error && <Alert tone="danger">{error}</Alert>}
      {notice && (
        <Alert role="status" tone="success">
          {notice}
        </Alert>
      )}
      <section
        aria-label="Upload a library document"
        className="grid gap-4 rounded-card border border-line bg-surface p-4"
      >
        <h2>Upload a document</h2>
        <form className="grid gap-4" onSubmit={upload}>
          <div className="grid gap-1">
            <FilePick
              accept={LIBRARY_ACCEPT}
              aria-label="Source (.md, .txt, .docx, .pptx)"
              choose="Choose source file"
              key={uploadKey}
              onChange={(event) => setFile(event.target.files?.[0] ?? null)}
              showFilename
            />
            <p className="text-[13px]/[18px] text-muted">
              .md, .txt, .docx, .pptx
            </p>
          </div>
          <div className="flex items-end gap-2">
            <label className="grid min-w-0 flex-1 basis-0 gap-1">
              Title (optional)
              <input
                maxLength={200}
                onChange={(event) => setTitle(event.target.value)}
                value={title}
              />
            </label>
            <Button className="shrink-0" disabled={busy || !file} type="submit">
              Upload document
            </Button>
          </div>
        </form>
      </section>
      <section
        aria-label="Search the library"
        className="grid gap-4 rounded-card border border-line bg-surface p-4"
      >
        <h2>Search</h2>
        <form className="flex items-end gap-2" onSubmit={search}>
          <label className="grid min-w-0 flex-1 basis-0 gap-1">
            Search terms
            <input
              maxLength={200}
              onChange={(event) => setQuery(event.target.value)}
              value={query}
            />
          </label>
          <Button
            className="shrink-0"
            disabled={busy || !query.trim()}
            type="submit"
          >
            Search library
          </Button>
        </form>
        {hits !== null &&
          (hits.length === 0 ? (
            <p className="text-[13px]/[18px] text-muted">
              No matching excerpts.
            </p>
          ) : (
            <ul aria-label="Search results" className="space-y-2">
              {hits.map((hit) => (
                <li key={`${hit.version_id}#${hit.chunk}`}>
                  <strong>{hit.title}</strong> · version {hit.version_number} ·
                  excerpt {hit.chunk + 1}
                  <p className="text-sm">{hit.snippet}</p>
                  <Button
                    size="sm"
                    disabled={busy}
                    onClick={() =>
                      void run(async () => {
                        const [item] = await api.excerpts([
                          { version_id: hit.version_id, chunk: hit.chunk },
                        ]);
                        setExcerpt(item ?? null);
                      })
                    }
                    type="button"
                  >
                    Show excerpt
                  </Button>
                </li>
              ))}
            </ul>
          ))}
        {excerpt && (
          <figure className="rounded-card border border-line bg-surface p-3">
            <blockquote className="whitespace-pre-wrap">
              {excerpt.text}
            </blockquote>
            <figcaption className="text-sm">
              {excerpt.title}, version {excerpt.version_number}, excerpt{" "}
              {excerpt.chunk + 1} · SHA-256 {excerpt.version_sha256}
            </figcaption>
          </figure>
        )}
      </section>
      <section
        aria-label="Library documents"
        className="grid gap-4 rounded-card border border-line bg-surface p-4"
      >
        <h2>Documents</h2>
        <form
          className="flex items-end gap-2"
          onSubmit={(event) => {
            event.preventDefault();
            void run(async () => {
              await refresh(filter);
            });
          }}
        >
          <label className="grid min-w-0 flex-1 basis-0 gap-1">
            Filter titles
            <input
              onChange={(event) => setFilter(event.target.value)}
              value={filter}
            />
          </label>
          <Button className="shrink-0" disabled={busy} type="submit">
            Filter
          </Button>
        </form>
        {documents.length === 0 ? (
          <p className="text-[13px]/[18px] text-muted">
            No library documents are available.
          </p>
        ) : (
          <ul className="space-y-2">
            {documents.map((document) => (
              <li className="grid gap-1" key={document.id}>
                <Button
                  className="min-h-6 min-w-0 justify-self-start px-0 text-left font-medium wrap-anywhere text-accent underline hover:bg-transparent"
                  size="sm"
                  variant="ghost"
                  aria-pressed={selected?.id === document.id}
                  disabled={busy}
                  onClick={() => void run(() => open(document))}
                  type="button"
                >
                  {document.title}
                </Button>
                <p className="text-[13px]/[18px] text-muted">
                  Version {document.version}
                  {document.owner_id === user.id ? "" : " · shared with you"}
                </p>
              </li>
            ))}
          </ul>
        )}
      </section>
      {selected && (
        <section
          aria-label="Library document details"
          className="grid gap-4 rounded-card border border-line bg-surface p-4"
        >
          <h2>{selected.title}</h2>
          <ul aria-label="Versions" className="space-y-1">
            {versions.map((version) => (
              <li
                className="grid grid-cols-[minmax(0,1fr)_auto] items-center gap-2"
                key={version.id}
              >
                <span className="text-[13px]/[18px] text-muted">
                  Version {version.number} · {version.chunk_count}{" "}
                  {version.chunk_count === 1 ? "excerpt" : "excerpts"} ·{" "}
                  {formatBytes(version.size)}
                </span>
                <Button
                  size="sm"
                  disabled={busy}
                  onClick={() =>
                    void run(async () => {
                      save(
                        await readLibraryDownload(
                          await api.download(selected.id, version.id),
                        ),
                      );
                    })
                  }
                  type="button"
                >
                  Download version {version.number}
                </Button>
              </li>
            ))}
          </ul>
          {owned && (
            <>
              <form
                className="flex flex-wrap items-center gap-2"
                onSubmit={(event) => {
                  event.preventDefault();
                  if (!replacement) return;
                  void run(async () => {
                    const replaced = await api.replace(selected, replacement);
                    setReplacement(null);
                    await reopen(replaced.data);
                  }, "New library version published.");
                }}
              >
                <FilePick
                  accept={LIBRARY_ACCEPT}
                  aria-label="Replacement source"
                  choose="Choose replacement file"
                  onChange={(event) =>
                    setReplacement(event.target.files?.[0] ?? null)
                  }
                  showFilename
                />

                <Button disabled={busy || !replacement} type="submit">
                  Publish new version
                </Button>
              </form>
              <div className="space-y-2">
                <h3 className="text-sm font-medium">
                  Share with named accounts
                </h3>
                <label className="grid gap-1">
                  Account ID
                  <input
                    onChange={(event) => setGrantUser(event.target.value)}
                    value={grantUser}
                  />
                </label>
                <Button
                  size="sm"
                  disabled={busy || !grantUser.trim()}
                  onClick={() =>
                    void run(async () => {
                      const shared = await api.grant(
                        selected,
                        grantUser.trim(),
                      );
                      setGrantUser("");
                      await reopen(shared);
                    }, "Library document shared.")
                  }
                  type="button"
                >
                  Share document
                </Button>
                <ul className="divide-y divide-line">
                  {selected.shared_with.map((userId) => (
                    <li
                      className="grid grid-cols-[minmax(0,1fr)_auto] items-center gap-3 py-3"
                      key={userId}
                    >
                      <span className="font-mono text-xs wrap-anywhere text-muted">
                        {userId}
                      </span>
                      <Button
                        aria-label={`Revoke ${userId}`}
                        size="sm"
                        disabled={busy}
                        onClick={() =>
                          void run(async () => {
                            await reopen(await api.revoke(selected, userId));
                          }, "Library access revoked.")
                        }
                        type="button"
                      >
                        Revoke
                      </Button>
                    </li>
                  ))}
                </ul>
              </div>
              <Button
                size="sm"
                variant="danger-outline"
                disabled={busy}
                onClick={() =>
                  void run(async () => {
                    await api.remove(selected);
                    setSelected(null);
                    setVersions([]);
                    await refresh();
                  }, "Library document deleted.")
                }
                type="button"
              >
                Delete document
              </Button>
            </>
          )}
        </section>
      )}
    </div>
  );
}
