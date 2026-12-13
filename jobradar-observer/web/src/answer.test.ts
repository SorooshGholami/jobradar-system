import { describe, expect, it } from 'vitest';

import { answerBlocks, inlineParts, leadingRef, listedRefs } from './answer';

describe('Ask answer formatting', () => {
  it('keeps paragraphs and lists apart', () => {
    const text = 'Two roles fit.\nBoth are hybrid.\n\n- [R1] Linux admin\n- [R2] NOC\n1. third\nAfter the list.';
    expect(answerBlocks(text)).toEqual([
      { list: false, lines: ['Two roles fit.', 'Both are hybrid.'] },
      { list: true, lines: ['[R1] Linux admin', '[R2] NOC', 'third'] },
      { list: false, lines: ['After the list.'] },
    ]);
  });

  it('reads bold and refs and nothing else as markup', () => {
    expect(inlineParts('**Best:** [R3], see <b>x</b> and [R]')).toEqual([
      { kind: 'bold', text: 'Best:' },
      { kind: 'text', text: ' ' },
      { kind: 'ref', ref: 'R3' },
      { kind: 'text', text: ', see <b>x</b> and [R]' },
    ]);
  });

  it('finds list items that start with a role', () => {
    expect(leadingRef('[R3] — SOC on shifts')).toEqual({ ref: 'R3', rest: 'SOC on shifts' });
    expect(leadingRef('[R12]: hybrid')).toEqual({ ref: 'R12', rest: 'hybrid' });
    expect(leadingRef('see [R3]')).toBeNull();
    expect([...listedRefs('Top:\n- [R1] fits\n- also [R2]\n\n[R4] in text')]).toEqual(['R1']);
  });

  it('works for Persian text with refs', () => {
    expect(inlineParts('بهترین گزینه [R1] است')).toEqual([
      { kind: 'text', text: 'بهترین گزینه ' },
      { kind: 'ref', ref: 'R1' },
      { kind: 'text', text: ' است' },
    ]);
  });
});
