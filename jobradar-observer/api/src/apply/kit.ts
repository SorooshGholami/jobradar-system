import * as z from 'zod';

import type { CallUsage } from '../ask/agent';
import type { RoleDetails } from '../ask/jobradar-data';
import type { ApplyKitContent } from '../domain/types';

/** What the model must return (OpenAI structured output, strict: every field required). */
export const KIT_SCHEMA = z.object({
  cv_version: z.string().describe('CV-1, CV-2 or CV-3, from the CV versions in his profile'),
  cv_reason: z.string().describe('One sentence: why that CV version'),
  fit_summary: z.string().describe('Two or three sentences: why he fits this role, from his real experience'),
  cv_tweaks: z.array(z.string()).describe('3 to 5 short points to stress or reword in that CV for this post, only from his real experience'),
  gaps: z
    .array(z.object({ gap: z.string(), how_to_address: z.string() }))
    .describe('Up to 4 things the post asks for that he lacks, each with an honest way to address it'),
  cover_letter: z.string().describe('The cover letter in English, 150 to 250 words, paragraphs separated by blank lines'),
  work_permit_note: z.string().describe('One or two sentences he can use to raise his need for an employer-sponsored work permit'),
  questions_to_ask: z.array(z.string()).describe('2 or 3 questions for the recruiter about this role'),
});

export interface KitWriter {
  write(system: string, user: string): Promise<{ content: ApplyKitContent; usage: CallUsage }>;
}

export const KIT_SYSTEM = `You help the owner apply for one job in Europe (Poland, Netherlands, Germany, Estonia, or Sweden). You get his candidate profile and one job post with JobRadar's reading of it.
Rules:
- Use only facts from his profile and from the post. Never invent employers, years, degrees, certificates, tools, languages or results. When the post asks for something he lacks, say so under gaps instead of hiding it.
- He is not an EU citizen and needs an employer-sponsored work permit in the role's country. Do not claim he has a right to work in the target country or the EU. Raise the permit calmly and positively.
- Do not claim Polish, German, Dutch, Swedish, or Estonian unless his profile says so.
- Write in clear, plain English; no clichés ("I am writing to express my interest"), no exaggeration. The cover letter addresses the company by name when the post gives it, and is signed with his name from the profile (or "[Your name]" if none is there).
- cv_version is one of the CV versions his profile lists, picked for the role family of the post.`;

function list(items: string[]): string {
  return items.length ? items.join('; ') : 'none stated';
}

/** The user message: his profile, then the post and JobRadar's reading of it. */
export function kitPrompt(profile: string, role: RoleDetails): string {
  return `CANDIDATE PROFILE (profile.yaml)
${profile}

JOB POST
Title: ${role.title}
Company: ${role.company ?? 'not stated'}
Country: ${role.country ?? 'not stated'}
City: ${role.city ?? 'not stated'}
Board: ${role.source}
Work mode: ${role.workMode ?? 'not stated'}; contract: ${role.contract ?? 'not stated'}; Polish: ${role.polish ?? 'not stated'}; other languages: ${list(role.otherLanguages)}; years asked: ${role.yearsRequired ?? 'not stated'}
Salary: ${role.salary ?? 'not stated'}
Description:
${role.description ?? '(no description stored)'}

JOBRADAR'S READING
Score: ${role.score ?? 'none'} of 100; stage ${role.stage ?? 'none'}; role family ${role.family ?? 'unknown'}; CV suggested by JobRadar: ${role.cvVersion ?? 'none'}
Matched skills: ${list(role.matchedSkills)}
Missing skills: ${list(role.missingSkills)}
Red flags: ${list(role.redFlags)}
Foreigners / work permit evidence: ${role.foreignersEvidence ?? 'none stated'}`;
}
