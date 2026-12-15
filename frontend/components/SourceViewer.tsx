'use client';

import { type CSSProperties, useCallback, useEffect, useId, useRef, useState } from 'react';
import { ExternalLink, FileText, Flag, Loader2, X } from 'lucide-react';
import { authFetch } from '@/lib/auth';
import { fill, useLanguage } from '@/lib/i18n';
import Term from '@/components/Term';
import ChunkCard from '@/components/ChunkCard';
import type { ClaimFlag } from '@/components/CitedMarkdown';

// One numbered source of an agent answer: what "[n]" stands for (pipeline event "citations")
export interface CitedChunk {
  chunk_id: string;
  doc_id?: string;
  kind?: string;
  source: string;
  chunk_index?: number | null;
  url?: string | null;
  content: string;
}

export interface Citation {
  n: number;
  label: string;
  chunks: CitedChunk[];
}

interface Location {
  type: 'pdf' | 'url' | 'gone' | 'none'; // gone: the kommun no longer publishes the PDF (its site answered 404)
  page?: number;
  found?: boolean;
  highlighted?: boolean;
  pdf_url?: string;
  view?: { zoom: number; left: number; top: number } | null; // zoom on the highlighted passage
  url?: string;
  source_url?: string | null;
  needs_download?: boolean; // asked with download=false: the PDF must first come from the kommun's site
  source_host?: string | null;
}

async function locateChunk(chunkId: string, download = true): Promise<Location> {
  const query = new URLSearchParams({ chunk_id: chunkId, ...(download ? {} : { download: 'false' }) });
  const response = await authFetch(`/api/docs/locate?${query}`);
  if (!response.ok) throw new Error(`locate failed (${response.status})`);
  return response.json();
}

// A crawled PDF, or a web page / statute with its address. The 7 "legacy:" documents of the early prototype (963
// Vallentuna chunks, in every corpus) were added by hand without their file or URL: nothing to open.
// Citations saved by older versions carry no doc_id: the backend decides
function hasOriginal(chunk: CitedChunk): boolean {
  if (chunk.doc_id === undefined) return true;
  return !chunk.doc_id.startsWith('legacy:') && (chunk.doc_id.startsWith('pdf:') || Boolean(chunk.url));
}

// A web page or statute in a new tab, scrolled to the chunk's wording (Chrome text fragment)
export async function openPageAtChunk(chunkId: string): Promise<void> {
  const location = await locateChunk(chunkId);
  if (location.type === 'url' && location.url) window.open(location.url, '_blank', 'noopener,noreferrer');
  else throw new Error('No original page is available for this source.');
}

// A text with "{kommun}" in it: the word shown as a glossary Term (the English texts keep the Swedish word)
function WithKommun({ text }: { text: string }) {
  const [before, after] = text.split('{kommun}');
  return after === undefined ? <>{text}</> : <>{before}<Term term="kommun" />{after}</>;
}

// The text of a flagged claim, cut where its sentences without backing start and end. No cut (one part, not
// lacking) when the check named none, or when they make up the whole claim: there is then nothing to tell apart.
function claimParts(claim: ClaimFlag): { text: string; lacking: boolean }[] {
  const parts: { text: string; lacking: boolean }[] = [];
  let pos = 0;
  for (const sentence of claim.unbacked ?? []) {
    const at = sentence ? claim.text.indexOf(sentence, pos) : -1;
    if (at < 0) continue;
    if (at > pos) parts.push({ text: claim.text.slice(pos, at), lacking: false });
    parts.push({ text: sentence, lacking: true });
    pos = at + sentence.length;
  }
  if (pos < claim.text.length) parts.push({ text: claim.text.slice(pos), lacking: false });
  const partly = parts.some((part) => part.lacking) && parts.some((part) => !part.lacking && /[\p{L}\p{N}]/u.test(part.text));
  return partly ? parts : [{ text: claim.text, lacking: false }];
}

// The claim a flag was clicked on, on top of the panel (#138): the whole claim with the sentences lacking backing
// pointed out, and why it is flagged in one sentence
function ClaimView({ claim }: { claim: ClaimFlag }) {
  const { t } = useLanguage();
  const parts = claimParts(claim);
  const partly = parts.length > 1;
  const reason = claim.verdict === 'uncited' ? 'claim.reasonUncited'
    : partly ? 'claim.reasonPartly' : 'claim.reasonUnsupported';
  return (
    <section aria-label={t('claim.panelTitle')}
             className="ui-rise rounded-[14px] bg-danger-tint px-4 py-3.5" style={{ '--i': 1 } as CSSProperties}>
      <p className="text-[14.5px] leading-normal text-zinc-900 dark:text-zinc-100">
        {parts.map((part, index) => part.lacking ? (
          <mark key={index} title={t('claim.lacksBacking')}
                className="rounded-sm bg-red-200/80 px-0.5 text-inherit dark:bg-red-900/70">{part.text}</mark>
        ) : <span key={index}>{part.text}</span>)}
      </p>
      <p className="mt-2 flex items-start gap-1.5 text-[12.5px] text-danger">
        <Flag size={13} fill="currentColor" aria-hidden className="mt-0.5 shrink-0" />
        <span>{t(reason)}</span>
      </p>
    </section>
  );
}

// The links that open a source's document: blue text, a tint under the pointer, the icon nudging up and right
const LINK = 'ui-link inline-flex h-8 items-center gap-1.5 rounded-[9px] px-2.5 text-[13px] font-medium text-brand-ink transition-colors hover:bg-brand-tint';

const CLOSE_MS = 160; // the glide out, a little under the animation's length so no frame shows it gone
// The docked panel (440 px, globals.css) leaves the chat at least 496 px beside the 264 px sidebar: under this
// window width the panel is an overlay
const DOCK_MIN_WIDTH = 1200;
const MAX_STAGGERED = 8; // the chunks after these come in with them: a long list never waits for its turn

// Side panel: the cited chunks, and the original document opened where the chunk is
// (PDF at its page with the chunk highlighted, or the web page / statute scrolled to it by Chrome).
// n = 0: not a citation (Database view); autoOpen: open the first chunk's document right away.
// supporting: chunk_id -> the sentences of that chunk that back a claim of the answer (claim check, issue #84),
// underlined in that chunk's card only; a chunk missing from it, or no `supporting` at all, shows no underline.
// claim: the flagged claim the panel was opened for (#138), shown on top of the chunks it cites (`citation` then
// holds those chunks, none for an uncited claim, with n = 0); like `supporting`, beside the citation (ADR-0015)
// dock: the panel sits beside the chat, in the place the chat renders it at, so the answer stays readable next
// to its sources; without it, on a narrow window, and once a PDF is open (a page needs the width) the panel
// lies over the page.
// Opening moves the keyboard focus to the panel, closing gives it back to what opened it.
export default function SourceViewer({ citation, onClose, autoOpen = false, supporting = {}, claim, dock }: {
  citation: Citation;
  onClose: () => void;
  autoOpen?: boolean;
  supporting?: Record<string, string[]>;
  claim?: ClaimFlag;
  dock?: boolean;
}) {
  const { t } = useLanguage();
  const [pdf, setPdf] = useState<{ blobUrl: string; url: string; page: number; note: string } | null>(null);
  const [loading, setLoading] = useState<string | null>(null);
  const [status, setStatus] = useState<string | null>(null); // what the open click is waiting for
  const [error, setError] = useState<string | null>(null);
  // locate found the chunk's wording on no page of its PDF: the notice, and the PDF to open from page 1 on request
  const [notFound, setNotFound] = useState<{ chunkId: string; pdfUrl: string } | null>(null);

  // The latest click: a slower earlier request (or one for the previous citation) must not replace its result
  const request = useRef(0);

  // Closing glides the panel out before it is taken away (CLOSE_MS matches the animation in globals.css)
  const [closing, setClosing] = useState(false);
  const closeTimer = useRef<ReturnType<typeof setTimeout>>(undefined);

  const panelRef = useRef<HTMLElement>(null);
  const openerRef = useRef<Element | null>(null); // the number, flag or button that opened the panel
  const titleId = useId();

  // A new citation closes the previous PDF and calls off a close on its way; object URLs are released
  useEffect(() => {
    if (!panelRef.current?.contains(document.activeElement)) openerRef.current = document.activeElement;
    panelRef.current?.focus({ preventScroll: true });
    request.current += 1;
    setPdf(null);
    setError(null);
    setNotFound(null);
    setLoading(null);
    clearTimeout(closeTimer.current);
    setClosing(false);
  }, [citation]);
  useEffect(() => () => clearTimeout(closeTimer.current), []);
  useEffect(() => () => { if (pdf) URL.revokeObjectURL(pdf.blobUrl); }, [pdf]);

  // At once where motion is reduced or cannot be asked about
  const close = useCallback(() => {
    const finish = () => {
      onClose();
      if (openerRef.current instanceof HTMLElement && openerRef.current.isConnected) openerRef.current.focus();
    };
    const still = typeof window.matchMedia !== 'function' || window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    if (still) return finish();
    setClosing(true);
    clearTimeout(closeTimer.current);
    closeTimer.current = setTimeout(finish, CLOSE_MS);
  }, [onClose]);

  // Wide enough for the dock, followed as the window is resized
  const [wide, setWide] = useState(() => window.innerWidth >= DOCK_MIN_WIDTH);
  useEffect(() => {
    const onResize = () => setWide(window.innerWidth >= DOCK_MIN_WIDTH);
    window.addEventListener('resize', onResize);
    return () => window.removeEventListener('resize', onResize);
  }, []);

  useEffect(() => {
    // Not an Escape something else took (the sidebar's rename field cancels on it)
    const onKey = (event: KeyboardEvent) => { if (event.key === 'Escape' && !event.defaultPrevented) close(); };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [close]);

  // Fetched with the auth header, shown from a blob URL: the browser's PDF viewer opens it at #page
  const showPdf = async (pdfUrl: string, page: number, view: Location['view'], note: string, mine: number) => {
    setStatus(t('source.openingPdf'));
    const file = await authFetch(pdfUrl);
    if (!file.ok) throw new Error(`PDF failed (${file.status})`);
    const blob = await file.blob();
    if (mine !== request.current) return;
    const blobUrl = URL.createObjectURL(blob);
    const zoom = view ? `&zoom=${view.zoom},${view.left},${view.top}` : '';
    // no thumbnail pane: more room for the page
    setPdf({ blobUrl, url: `${blobUrl}#page=${page}${zoom}&navpanes=0`, page, note });
  };

  // Runs one open request: the latest click wins, the button of `chunkId` waits meanwhile
  const run = async (chunkId: string, work: (mine: number) => Promise<void>) => {
    const mine = ++request.current;
    setLoading(chunkId);
    setStatus(null);
    setError(null);
    setNotFound(null);
    try {
      await work(mine);
    } catch (exc) {
      if (mine === request.current) setError(exc instanceof Error ? exc.message : String(exc));
    } finally {
      if (mine === request.current) {
        setLoading(null);
        setStatus(null);
      }
    }
  };

  const openFromStart = (chunkId: string, pdfUrl: string) => run(chunkId, (mine) =>
    showPdf(pdfUrl, 1, null, t('source.openedFromStart'), mine));

  const open = (chunk: CitedChunk) => run(chunk.chunk_id, async (mine) => {
    // First ask without downloading: an install without the crawled PDFs (corpus on Neon) fetches the PDF from
    // the kommun's site, which can take seconds, so the viewer says so before the download starts
    let location = await locateChunk(chunk.chunk_id, false);
    if (mine !== request.current) return;
    if (location.needs_download) {
      setStatus(fill(t('source.downloading'), { host: location.source_host ?? t('source.kommunWebsite') }));
      location = await locateChunk(chunk.chunk_id);
      if (mine !== request.current) return;
    }
    if (location.type === 'pdf' && location.pdf_url && location.found === false) {
      // Page 1 holds nothing the citation points at: say so, and open the PDF only when asked
      setNotFound({ chunkId: chunk.chunk_id, pdfUrl: location.pdf_url });
    } else if (location.type === 'pdf' && location.pdf_url) {
      const page = location.page ?? 1;
      await showPdf(location.pdf_url, page, location.view ?? null,
        fill(t(location.highlighted ? 'source.pageHighlighted' : 'source.pageNoHighlight'), { page: String(page) }), mine);
    } else if (location.type === 'url' && location.url) {
      window.open(location.url, '_blank', 'noopener,noreferrer');
    } else if (location.type === 'gone') {
      setError(fill(t('source.removedFromSite'), { host: location.source_host ?? t('source.kommunWebsite') }));
    } else {
      setError(t('source.noOriginalDocument'));
    }
  });

  useEffect(() => {
    if (autoOpen && citation.chunks.length > 0) open(citation.chunks[0]);
  }, [citation, autoOpen]);

  const docked = dock && wide && !pdf;
  return (
    <div
      className={docked
        ? `source-dock h-full border-l border-zinc-200 dark:border-zinc-800 ${closing ? 'closing' : ''}`
        : `source-backdrop fixed inset-0 z-50 flex justify-end bg-zinc-900/10 dark:bg-black/40 ${closing ? 'closing' : ''}`}
      onClick={docked ? undefined : close}
    >
      <aside
        ref={panelRef}
        tabIndex={-1}
        role={docked ? undefined : 'dialog'}
        aria-modal={docked ? undefined : true}
        aria-labelledby={titleId}
        className={`source-panel flex h-full flex-col bg-white outline-none dark:bg-zinc-900 ${docked
          ? '' // as wide as the dock (globals.css)
          : `w-full border-l border-zinc-200 shadow-[0_0_0_1px_rgba(20,24,30,0.06),-16px_0_48px_rgba(20,24,30,0.14)] dark:border-zinc-800 ${pdf ? 'max-w-6xl' : 'max-w-xl'}`}`}
        onClick={(event) => event.stopPropagation()}
      >
        <header className="flex items-start gap-3 px-[22px] pb-2 pt-5">
          <div className="ui-rise flex min-w-0 flex-1 items-start gap-2.5 pt-1" style={{ '--i': 0 } as CSSProperties}>
            {claim && <Flag size={14} fill="currentColor" aria-hidden className="mt-1 shrink-0 text-danger" />}
            {citation.n > 0 && (
              <span className="grid h-[22px] min-w-[22px] shrink-0 place-items-center rounded-[7px] bg-brand px-1 text-[11.5px] font-semibold text-white">
                {citation.n}
              </span>
            )}
            <h2 id={titleId} className="min-w-0 flex-1 font-display text-base font-semibold leading-snug tracking-[-0.01em] text-zinc-900 dark:text-zinc-100">{citation.label}</h2>
          </div>
          <button onClick={close} className="ui-close ui-icon-button grid size-8 shrink-0 place-items-center rounded-[10px]" title={t('source.close')}>
            <X size={17} />
          </button>
        </header>

        <div className={`flex min-h-0 flex-1 ${pdf ? 'flex-row' : 'flex-col'}`}>
          <div className={`space-y-4 overflow-y-auto px-[22px] pb-5 pt-2 ${pdf ? 'w-80 shrink-0' : ''}`}>
            {claim && <ClaimView claim={claim} />}
            {citation.chunks.map((chunk, index) => (
              <div key={chunk.chunk_id} className="ui-rise space-y-1.5" style={{ '--i': Math.min(index, MAX_STAGGERED) + 2 } as CSSProperties}>
                <ChunkCard source={chunk.source} chunkIndex={chunk.chunk_index} content={chunk.content} defaultOpen={!pdf}
                  underline={supporting[chunk.chunk_id]} />
                {hasOriginal(chunk) ? (
                  // Only this button waits: another chunk can still be opened (the latest click wins)
                  <button
                    onClick={() => open(chunk)}
                    disabled={loading === chunk.chunk_id}
                    className={`${LINK} disabled:opacity-50`}
                  >
                    {chunk.doc_id?.startsWith('pdf:') ? t('source.openPdf') : t('source.openOriginal')}
                    {loading === chunk.chunk_id ? <Loader2 size={14} className="animate-spin" /> :
                      chunk.doc_id?.startsWith('pdf:') ? <FileText size={14} /> : <ExternalLink size={14} />}
                  </button>
                ) : (
                  <p className="text-xs italic text-zinc-500 dark:text-zinc-400">
                    {t('source.noOriginalKept')}
                  </p>
                )}
                {chunk.url && chunk.doc_id?.startsWith('pdf:') && (
                  <a
                    href={chunk.url}
                    target="_blank"
                    rel="noreferrer"
                    title={chunk.url}
                    className={LINK}
                  >
                    <span><WithKommun text={t('source.onKommunWebsite')} /></span> <ExternalLink size={14} />
                  </a>
                )}
                {notFound?.chunkId === chunk.chunk_id && (
                  <div role="alert" className="space-y-1.5 rounded-xl border border-amber-300 bg-amber-50 px-3 py-2 text-xs text-amber-800 dark:border-amber-700 dark:bg-amber-950 dark:text-amber-200">
                    <p>{t('source.passageNotFound')}</p>
                    <button
                      onClick={() => openFromStart(notFound.chunkId, notFound.pdfUrl)}
                      className="inline-flex items-center gap-1.5 rounded-lg border border-amber-300 px-2.5 py-1 hover:border-amber-500 dark:border-amber-700"
                    >
                      <FileText size={12} /> {t('source.openFromPage1')}
                    </button>
                  </div>
                )}
                {loading === chunk.chunk_id && status && (
                  <p role="status" className="text-xs text-zinc-500 dark:text-zinc-400">{status}</p>
                )}
              </div>
            ))}
            {error && <p className="text-xs text-red-600 dark:text-red-400">{error}</p>}
          </div>

          {pdf && (
            <div className="ui-fade mb-4 mr-4 mt-2 flex min-w-0 flex-1 flex-col overflow-hidden rounded-[14px] border border-zinc-200 dark:border-zinc-700">
              <p className="border-b border-zinc-200 px-3.5 py-2.5 text-[12.5px] text-zinc-500 dark:border-zinc-700 dark:text-zinc-400">{pdf.note}</p>
              {/* key: a new page reloads the viewer (the #page fragment alone does not navigate) */}
              <iframe key={pdf.url} src={pdf.url} className="min-h-0 flex-1 border-0" title={citation.label} />
            </div>
          )}
        </div>
      </aside>
    </div>
  );
}
