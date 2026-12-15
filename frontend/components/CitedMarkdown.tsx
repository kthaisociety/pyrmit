'use client';

import { createContext, useContext, useState, type ReactNode } from 'react';
import ReactMarkdown from 'react-markdown';
import type { Citation } from '@/components/SourceViewer';
import { Flag } from 'lucide-react';
import { fill, useLanguage } from '@/lib/i18n';

// "[1]", "[2; 4]", "[1, 3]" -> one markdown link per number (#cite-n), rendered as clickable chips.
// The agent also mixes law references into the group, sometimes nested: "[2; MB 7 kap. 15 §]",
// "[1; MB 7 kap. 15 § [2]]", "[MB 7 kap. 18 c §§ [4] [5]; Ydre's form [1]]". The numbers become chips and the
// references follow in italics. Groups without a number (and markdown links) are left as they are.
const MARK = (n: string) => `\u0000${n}\u0001`; // placeholder for a number found in an inner group
const MARKS = /\u0000(\d+)\u0001/g;
const CHIP = (n: string) => `[${n}](#cite-${n})`;

export function linkCitations(body: string): string {
  // 1. Inner groups of numbers only -> placeholders, so an outer group no longer contains brackets
  const marked = body.replace(/\[(\d{1,3}(?:\s*[;,]\s*\d{1,3})*)\](?!\()/g, (_: string, numbers: string) =>
    numbers.split(/\s*[;,]\s*/).map(MARK).join(''));
  // 2. Outer groups mixing numbers / placeholders and references -> chips + references in italics
  const grouped = marked.replace(/\[([^\[\]\n]{1,300})\](?!\()/g, (whole: string, inner: string) => {
    const numbers: string[] = [];
    const references: string[] = [];
    for (const part of inner.split(/\s*;\s*/)) {
      let rest = part.replace(MARKS, (_: string, n: string) => { numbers.push(n); return ' '; }).trim();
      if (/^\d{1,3}(\s*,\s*\d{1,3})*$/.test(rest)) {
        numbers.push(...rest.split(/\s*,\s*/));
        rest = '';
      }
      if (rest) references.push(rest.replace(/\s+/g, ' '));
    }
    if (numbers.length === 0) return whole;
    const chips = [...new Set(numbers)].map(CHIP).join('');
    return references.length ? `${chips} *(${references.join('; ')})*` : chips;
  });
  // 3. Placeholders that were not inside an outer group
  return grouped.replace(MARKS, (_: string, n: string) => CHIP(n));
}

// A claim of the answer that its sources do not back after the claim check (issue #82). `text` is an exact
// substring of the answer without citation markers; `unbacked` the sentences of it that lack backing, each an exact
// substring of `text` (absent or empty: the check did not say, the whole claim is flagged); `chunk_ids` the chunks
// the claim cites (none for an uncited claim).
export interface ClaimFlag {
  text: string;
  verdict: 'unsupported' | 'uncited';
  unbacked?: string[];
  chunk_ids?: string[];
}

// What a flag says on hover, by verdict (the page's dictionaries)
export const FLAG_HOVER = { unsupported: 'claim.unsupported', uncited: 'claim.uncited' } as const;

// The red flag after a flagged text (#138): its hover text is its name, a click opens the claim
function FlagButton({ label, onClick, onHover }: {
  label: string;
  onClick: () => void;
  onHover?: (hovered: boolean) => void;
}) {
  return (
    <button type="button" title={label} aria-label={label} onClick={onClick}
            onMouseEnter={() => onHover?.(true)} onMouseLeave={() => onHover?.(false)}
            onFocus={() => onHover?.(true)} onBlur={() => onHover?.(false)}
            className="ui-flag ml-0.5 inline-flex translate-y-[2px] rounded-md p-1 align-baseline">
      <Flag size={12} fill="currentColor" aria-hidden />
    </button>
  );
}

// A text of the answer a flag is about: unmarked, tinted only while its flag is hovered or focused
// (open: its sources are shown in the source panel)
function FlaggedText({ label, onOpen, open = false, children }: {
  label: string;
  onOpen: () => void;
  open?: boolean;
  children: ReactNode;
}) {
  const [hovered, setHovered] = useState(false);
  return (
    <>
      <mark data-tinted={hovered || open} className="ui-claim">
        {children}
      </mark>
      {'⁠' /* word joiner: the flag never wraps to a line of its own */}
      <FlagButton label={label} onClick={onOpen} onHover={setHovered} />
    </>
  );
}

// While an answer is written, each of its words sits in a span of its own, so a new word fades in (class ui-word)
// and the words already there stay as they are. Code is left alone.
interface HastNode {
  type: string;
  tagName?: string;
  value?: string;
  properties?: Record<string, unknown>;
  children?: HastNode[];
}

function wrapWords(node: HastNode): void {
  if (!node.children || node.tagName === 'code' || node.tagName === 'pre') return;
  node.children = node.children.flatMap((child) => {
    if (child.type !== 'text' || !child.value?.trim()) {
      wrapWords(child);
      return [child];
    }
    return (child.value.match(/\s*\S+\s*/g) ?? []).map((word) => ({
      type: 'element', tagName: 'span', properties: { className: ['ui-word'] }, children: [{ type: 'text', value: word }],
    }));
  });
}

const fadeInWords = () => wrapWords;

// A flag's link becomes an element of a kind of its own. react-markdown names a paragraph's children by their tag
// and their place among that tag: a flag counted with the links would rename every citation number after it when
// the claim check arrives, and React would build those numbers again (entrance replayed, keyboard focus dropped)
const FLAG_TAG = 'claim-flag';

function tagFlags(node: HastNode): void {
  for (const child of node.children ?? []) {
    if (child.tagName === 'a' && String(child.properties?.href).startsWith('#flag-')) child.tagName = FLAG_TAG;
    tagFlags(child);
  }
}

const tagClaimFlags = () => tagFlags;

// A flag's text becomes markdown link text, which cannot hold brackets
const canMark = (text: string) => text.length > 0 && !/[[\]]/.test(text);

// Each flag's texts found in the body -> links to #flag-<its index>, rendered as a FlaggedText: the sentences that
// lack backing when the check named them and the answer holds them, else the whole claim. `missing`: the flags
// with no text found in the body.
function markFlags(body: string, flags: ClaimFlag[]): { marked: string; missing: ClaimFlag[]; shown: number } {
  let marked = body;
  const missing: ClaimFlag[] = [];
  let shown = 0; // red flags on the page: one per marked sentence (a claim may have several), one per listed claim
  const mark = (text: string, index: number): boolean => {
    const at = canMark(text) ? marked.indexOf(text) : -1;
    if (at < 0) return false;
    marked = `${marked.slice(0, at)}[${text}](#flag-${index})${marked.slice(at + text.length)}`;
    shown += 1;
    return true;
  };
  flags.forEach((flag, index) => {
    const sentences = (flag.unbacked ?? []).map((sentence) => sentence.trim());
    const found = sentences.filter((sentence) => mark(sentence, index)).length > 0 || mark(flag.text.trim(), index);
    if (!found) missing.push(flag);
  });
  return { marked, missing, shown: shown + missing.length };
}

// What a link of the answer's markdown needs to become a citation chip or a flagged text
interface Links {
  citations: Citation[];
  flags: ClaimFlag[];
  openFlag?: ClaimFlag;
  onOpen: (citation: Citation) => void;
  onOpenFlag?: (flag: ClaimFlag) => void;
}

const LinksContext = createContext<Links | null>(null);

// A link of the answer: a citation chip (#cite-n), a flagged text (#flag-i), else a link to another site. It
// reads the answer's citations and flags from the context, so it is the same component at every render: one made
// anew in CitedMarkdown would have React build every chip and flag again each time the chat re-renders, replaying
// their entrance and dropping the keyboard focus
function MarkdownLink({ href, children }: { href?: string; children?: ReactNode }) {
  const { t } = useLanguage();
  const links = useContext(LinksContext);
  if (links && href?.startsWith('#cite-')) {
    const citation = links.citations.find((item) => item.n === Number(href.slice(6)));
    return (
      <button
        type="button"
        onClick={() => citation && links.onOpen(citation)}
        disabled={!citation}
        title={citation?.label ?? t('source.detailsUnavailable')}
        className="ui-cite mx-0.5 inline-grid h-[19px] min-w-[19px] translate-y-[-1px] place-items-center rounded-md px-[5px] align-baseline text-[11px] font-semibold leading-none no-underline disabled:cursor-default disabled:bg-zinc-100 disabled:text-zinc-500 dark:disabled:bg-zinc-800"
      >
        {children}
      </button>
    );
  }
  const flag = links && href?.startsWith('#flag-') ? links.flags[Number(href.slice(6))] : undefined;
  if (links && flag) {
    return (
      <FlaggedText label={t(FLAG_HOVER[flag.verdict])} onOpen={() => links.onOpenFlag?.(flag)}
                   open={links.openFlag?.text === flag.text}>
        {children}
      </FlaggedText>
    );
  }
  return <a href={href} target="_blank" rel="noopener noreferrer">{children}</a>;
}

const COMPONENTS = { a: MarkdownLink, [FLAG_TAG]: MarkdownLink };
const PLUGINS = [tagClaimFlags];
const WRITING_PLUGINS = [tagClaimFlags, fadeInWords];

// Markdown answer whose [n] citations are chips opening the cited source (onOpen); used by the chat and the
// benchmark view. Each flag's text is left unmarked and followed by a red flag (#138) whose hover text says that
// the sources may not back the claim, or that it cites none, in the page language; hovering the flag tints the text
// it is about, a click hands the flag to onOpenFlag. A flag whose text is not in the answer is listed below it with
// its flag. When any claim is flagged, one line under the answer counts the flags shown (a claim judged sentence by
// sentence has one per sentence its sources do not back).
// openFlag: the flag whose sources are open (its text stays tinted); writing: the answer's text is still coming,
// so its new words fade in.
export default function CitedMarkdown({ body, citations, onOpen, flags = [], onOpenFlag, openFlag, writing = false }: {
  body: string;
  citations: Citation[];
  onOpen: (citation: Citation) => void;
  flags?: ClaimFlag[];
  onOpenFlag?: (flag: ClaimFlag) => void;
  openFlag?: ClaimFlag;
  writing?: boolean;
}) {
  const { marked, missing, shown } = markFlags(citations.length > 0 ? linkCitations(body) : body, flags);
  const { t } = useLanguage();
  return (
    <>
    <LinksContext.Provider value={{ citations, flags, openFlag, onOpen, onOpenFlag }}>
      <ReactMarkdown rehypePlugins={writing ? WRITING_PLUGINS : PLUGINS} components={COMPONENTS}>
        {marked}
      </ReactMarkdown>
    </LinksContext.Provider>
    {missing.length > 0 && (
      <ul className="mt-2 list-none space-y-1 pl-0 text-xs text-zinc-600 dark:text-zinc-300">
        {missing.map((flag) => (
          <li key={flag.text} className="pl-0">
            <FlagButton label={t(FLAG_HOVER[flag.verdict])} onClick={() => onOpenFlag?.(flag)} />{' '}
            <span>{flag.text}</span>
          </li>
        ))}
      </ul>
    )}
    {/* Counts the red flags the reader sees: a claim of several sentences gets one flag per sentence not backed,
        so counting claims said "3 claims" under 4 flags */}
    {shown > 0 && (
      <p className="mt-3 flex items-center gap-1.5 text-[13px] text-danger">
        <Flag size={12} fill="currentColor" aria-hidden className="shrink-0" />
        {shown === 1 ? t('claim.countOne') : fill(t('claim.countMany'), { n: String(shown) })}
      </p>
    )}
    </>
  );
}
