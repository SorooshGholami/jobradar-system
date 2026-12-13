/** The few bits of formatting an Ask answer may use: paragraphs, "- " lists, **bold** and [R3]. */

export interface AnswerBlock {
  list: boolean;
  lines: string[];
}

export type InlinePart = { kind: 'text'; text: string } | { kind: 'bold'; text: string } | { kind: 'ref'; ref: string };

const BULLET = /^\s*(?:[-*•]|\d+[.)])\s+/;

/** Paragraphs (lines kept together until a blank line) and lists (bullet lines in a row). */
export function answerBlocks(text: string): AnswerBlock[] {
  const blocks: AnswerBlock[] = [];
  let open: AnswerBlock | null = null;
  for (const line of text.split(/\r?\n/)) {
    if (!line.trim()) {
      open = null;
      continue;
    }
    const list = BULLET.test(line);
    const content = list ? line.replace(BULLET, '') : line;
    if (open && open.list === list) open.lines.push(content);
    else {
      open = { list, lines: [content] };
      blocks.push(open);
    }
  }
  return blocks;
}

/** A list item that starts with a ref ("[R3] reason") is shown as that role's card with the reason. */
export function leadingRef(line: string): { ref: string; rest: string } | null {
  const match = /^\s*\[(R\d+)\]\s*(?:[—–:-]\s*)?(.*)$/.exec(line);
  return match ? { ref: match[1], rest: match[2].trim() } : null;
}

/** Refs the answer's lists show as cards, so the cards below the answer leave them out. */
export function listedRefs(text: string): Set<string> {
  const refs = new Set<string>();
  for (const block of answerBlocks(text)) {
    if (!block.list) continue;
    for (const line of block.lines) {
      const found = leadingRef(line);
      if (found) refs.add(found.ref);
    }
  }
  return refs;
}

/** One line split into plain text, **bold** and [R3] refs. Nothing else is markup. */
export function inlineParts(line: string): InlinePart[] {
  return line
    .split(/(\*\*[^*]+\*\*|\[R\d+\])/g)
    .filter((part) => part !== '')
    .map((part): InlinePart => {
      const ref = /^\[(R\d+)\]$/.exec(part)?.[1];
      if (ref) return { kind: 'ref', ref };
      if (part.length > 4 && part.startsWith('**') && part.endsWith('**')) return { kind: 'bold', text: part.slice(2, -2) };
      return { kind: 'text', text: part };
    });
}
