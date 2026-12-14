// Chat answers as Markdown (AID-79): what the copy buttons put on the clipboard and what the export downloads.
import type { Citation } from '@/components/SourceViewer';

const SOURCES_MARKER = '\n\n---\n**Sources**\n';

/** An answer's text split from the source list the server appends to it ("- label", or "- [n] label"). */
export function parseAssistantContent(content: string): { body: string; sources: string[] } {
  const markerIndex = content.lastIndexOf(SOURCES_MARKER);

  if (markerIndex === -1) {
    return { body: content, sources: [] };
  }

  const body = content.slice(0, markerIndex).trimEnd();
  const sources = content
    .slice(markerIndex + SOURCES_MARKER.length)
    .split('\n')
    .map((line) => line.trim())
    .filter((line) => line.startsWith('- '))
    .map((line) => line.slice(2).trim().replace(/^\[\d+\]\s*/, '')) // agent answers: "- [n] label"
    .filter(Boolean);

  return { body, sources };
}

/** The source list of an answer in Markdown: its numbered citations, linked to their page when they have one, else
 * the plain source labels. Empty when the answer has no sources. */
export function sourcesMarkdown(sources: string[], citations: Citation[], heading: string): string {
  const lines = citations.length > 0
    ? citations.map((citation) => {
        const url = citation.chunks.find((chunk) => chunk.url)?.url;
        return `- [${citation.n}] ${url ? `[${citation.label}](${url})` : citation.label}`;
      })
    : sources.map((source) => `- ${source}`);
  return lines.length > 0 ? `**${heading}**\n${lines.join('\n')}` : '';
}

/** An answer as Markdown: its text, followed with `withSources` by its source list (citation numbers kept). */
export function answerMarkdown(content: string, citations: Citation[], withSources: boolean, heading: string): string {
  const { body, sources } = parseAssistantContent(content);
  const list = withSources ? sourcesMarkdown(sources, citations, heading) : '';
  return list ? `${body}\n\n${list}` : body;
}

export interface ExportedMessage {
  role: string;
  content: string;
  citations: Citation[];
  stopped?: boolean;
}

export interface ExportLabels {
  title: string;
  you: string;
  assistant: string;
  sources: string;
  stopped: string;
}

/** A whole conversation as one Markdown document: each question, then each answer with its sources. */
export function conversationMarkdown(messages: ExportedMessage[], labels: ExportLabels): string {
  const parts = [`# ${labels.title}`];
  for (const message of messages) {
    if (message.role === 'user') {
      parts.push(`## ${labels.you}`, message.content.trim());
    } else if (message.role === 'assistant' && (message.content.trim() || message.stopped)) {
      parts.push(`## ${labels.assistant}`);
      const answer = answerMarkdown(message.content, message.citations, true, labels.sources).trim();
      if (answer) parts.push(answer);
      if (message.stopped) parts.push(`_${labels.stopped}_`);
    }
  }
  return `${parts.join('\n\n')}\n`;
}

/** Download `text` as a Markdown file: no link to the conversation leaves the browser. */
export function downloadMarkdown(fileName: string, text: string): void {
  const url = URL.createObjectURL(new Blob([text], { type: 'text/markdown;charset=utf-8' }));
  const link = document.createElement('a');
  link.href = url;
  link.download = fileName;
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
}
