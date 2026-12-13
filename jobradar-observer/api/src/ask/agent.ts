import { AIMessage, HumanMessage, SystemMessage, ToolMessage, type BaseMessage } from '@langchain/core/messages';
import type { StructuredToolInterface } from '@langchain/core/tools';

/** What the loop needs from a chat model: LangChain's ChatOpenAI, or a fake in tests. */
export interface ToolCallingModel {
  bindTools(tools: StructuredToolInterface[], kwargs?: { tool_choice?: 'auto' | 'none' }): { invoke(messages: BaseMessage[]): Promise<AIMessage> };
}

export interface CallUsage {
  inputTokens: number | null;
  outputTokens: number | null;
  reasoningTokens: number | null;
}

/** The model's text, whether it came as a string or as content blocks. */
export function messageText(message: AIMessage): string {
  if (typeof message.content === 'string') return message.content;
  return message.content
    .map((block) => (typeof block === 'string' ? block : block.type === 'text' && typeof block.text === 'string' ? block.text : ''))
    .join('');
}

export function usageOf(message: AIMessage): CallUsage {
  const usage = message.usage_metadata;
  return {
    inputTokens: usage?.input_tokens ?? null,
    outputTokens: usage?.output_tokens ?? null,
    reasoningTokens: usage?.output_token_details?.reasoning ?? null,
  };
}

/** Tool calls one model turn may make; more are answered with an error instead of run. */
const MAX_TOOLS_PER_TURN = 4;
const LAST_TURN_NOTE = 'You have no more tool calls. Answer now from what the tools returned; say what is missing if anything is.';
const NO_ANSWER = 'The model ran out of steps before it answered. Try a narrower question.';

/**
 * Answers one question with LangChain tool calling: the model picks tools, the tools read
 * JobRadar's data, and the results go back until it answers. At most `maxCalls` model calls;
 * the last one may not call tools, so every question ends with an answer.
 */
export async function runAgent(input: {
  system: string;
  /** Earlier turns of the conversation (questions and answers only), oldest first. */
  history?: { question: string; answer: string }[];
  question: string;
  model: ToolCallingModel;
  tools: StructuredToolInterface[];
  maxCalls: number;
  /** Runs before each model call; throws to stop (the day's budget is spent). */
  beforeCall: () => void;
  afterCall: (usage: CallUsage, answered: boolean) => void;
}): Promise<{ answer: string; calls: number }> {
  const byName = new Map(input.tools.map((item) => [item.name, item]));
  const withTools = input.model.bindTools(input.tools);
  const answerOnly = input.model.bindTools(input.tools, { tool_choice: 'none' });
  const messages: BaseMessage[] = [new SystemMessage(input.system)];
  for (const turn of input.history ?? []) messages.push(new HumanMessage(turn.question), new AIMessage(turn.answer));
  messages.push(new HumanMessage(input.question));

  for (let call = 1; call <= input.maxCalls; call += 1) {
    const last = call === input.maxCalls;
    if (last) messages.push(new HumanMessage(LAST_TURN_NOTE));
    input.beforeCall();
    let reply: AIMessage;
    try {
      reply = await (last ? answerOnly : withTools).invoke(messages);
    } catch (error) {
      input.afterCall({ inputTokens: null, outputTokens: null, reasoningTokens: null }, false);
      throw error;
    }
    input.afterCall(usageOf(reply), true);
    messages.push(reply);

    const calls = reply.tool_calls ?? [];
    if (calls.length === 0 || last) {
      const answer = messageText(reply).trim();
      return { answer: answer || NO_ANSWER, calls: call };
    }
    for (const [index, toolCall] of calls.entries()) {
      const found = byName.get(toolCall.name);
      let content: string;
      if (index >= MAX_TOOLS_PER_TURN) content = JSON.stringify({ error: `At most ${MAX_TOOLS_PER_TURN} tool calls per turn.` });
      else if (!found) content = JSON.stringify({ error: `No tool called ${toolCall.name}.` });
      else {
        try {
          content = String(await found.invoke(toolCall.args));
        } catch (error) {
          // Arguments that do not fit the tool's schema: the model can read this and try again.
          content = JSON.stringify({ error: error instanceof Error ? error.message.slice(0, 300) : String(error) });
        }
      }
      messages.push(new ToolMessage({ content, tool_call_id: toolCall.id ?? `call_${call}_${index}`, name: toolCall.name }));
    }
  }
  return { answer: NO_ANSWER, calls: input.maxCalls };
}
