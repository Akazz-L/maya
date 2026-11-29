// A deterministic Anthropic Messages API for the E2E suite. The backend reaches
// it through ANTHROPIC_BASE_URL with the real SDK, so the requests it sends and
// the event stream it parses are the production ones. The reply is chosen from
// the request itself, which is how a spec steers it:
//
// - the chapter chat (its request offers write_draft): "Draft: <prose>" gets a
//   short reply and a write_draft proposal of <prose>; any other message gets
//   "You said: <message>".
// - a selection rewrite: the passage, upper-cased.
// - anything else: one line of text.
import { createServer, type ServerResponse } from 'node:http';

type Block =
  | { type: 'text'; text: string }
  | { type: 'tool_use'; id: string; name: string; input: Record<string, unknown> };

interface MessagesRequest {
  model?: string;
  max_tokens?: number;
  stream?: boolean;
  tools?: { name: string }[];
  messages?: { content: string | { type: string; text?: string }[] }[];
}

const between = (text: string, start: string, end?: string): string | null => {
  const from = text.indexOf(start);
  if (from === -1) return null;
  const rest = text.slice(from + start.length);
  return end && rest.includes(end) ? rest.slice(0, rest.indexOf(end)) : rest;
};

function lastUserText(req: MessagesRequest): string {
  const content = req.messages?.at(-1)?.content ?? '';
  if (typeof content === 'string') return content;
  return content.map((b) => b.text ?? '').join('');
}

function reply(req: MessagesRequest): Block[] {
  const prompt = lastUserText(req);
  if (req.tools?.some((t) => t.name === 'write_draft')) {
    const message = between(prompt, "WRITER'S MESSAGE:\n") ?? '';
    const draft = /^Draft: (.+)$/s.exec(message)?.[1];
    if (draft) {
      return [
        { type: 'text', text: 'Here is a first draft.' },
        {
          type: 'tool_use',
          id: 'toolu_e2e',
          name: 'write_draft',
          input: { mode: 'replace', text: draft },
        },
      ];
    }
    return [{ type: 'text', text: `You said: ${message}` }];
  }
  const passage = between(prompt, 'PASSAGE TO REWRITE:\n', '\n\nCONTEXT AFTER');
  if (passage !== null) return [{ type: 'text', text: passage.toUpperCase() }];
  return [{ type: 'text', text: 'A reply from the fake model.' }];
}

/** Split into a few pieces, so every reply arrives as several deltas. */
const pieces = (text: string): string[] => text.match(/.{1,12}/gs) ?? [];

const USAGE = { input_tokens: 100, output_tokens: 50 };

function message(req: MessagesRequest, content: Block[]) {
  return {
    id: 'msg_e2e',
    type: 'message',
    role: 'assistant',
    model: req.model,
    content,
    stop_reason: content.some((b) => b.type === 'tool_use') ? 'tool_use' : 'end_turn',
    stop_sequence: null,
    usage: USAGE,
  };
}

async function stream(res: ServerResponse, req: MessagesRequest, blocks: Block[]) {
  res.writeHead(200, { 'Content-Type': 'text/event-stream', 'Cache-Control': 'no-cache' });
  const send = (data: { type: string } & Record<string, unknown>) =>
    new Promise((resolve) =>
      res.write(`event: ${data.type}\ndata: ${JSON.stringify(data)}\n\n`, resolve),
    );

  const final = message(req, blocks);
  await send({
    type: 'message_start',
    message: { ...final, content: [], stop_reason: null, usage: { ...USAGE, output_tokens: 0 } },
  });
  for (const [index, block] of blocks.entries()) {
    if (block.type === 'text') {
      await send({ type: 'content_block_start', index, content_block: { type: 'text', text: '' } });
      for (const text of pieces(block.text)) {
        await send({ type: 'content_block_delta', index, delta: { type: 'text_delta', text } });
      }
    } else {
      await send({ type: 'content_block_start', index, content_block: { ...block, input: {} } });
      for (const partial_json of pieces(JSON.stringify(block.input))) {
        await send({
          type: 'content_block_delta',
          index,
          delta: { type: 'input_json_delta', partial_json },
        });
      }
    }
    await send({ type: 'content_block_stop', index });
  }
  await send({
    type: 'message_delta',
    delta: { stop_reason: final.stop_reason, stop_sequence: null },
    usage: { output_tokens: USAGE.output_tokens },
  });
  await send({ type: 'message_stop' });
  res.end();
}

const server = createServer((request, res) => {
  if (request.method !== 'POST' || !request.url?.startsWith('/v1/messages')) {
    // Playwright polls this until the server is up.
    res.writeHead(request.method === 'GET' ? 200 : 404).end();
    return;
  }
  let raw = '';
  request.on('data', (chunk) => (raw += chunk));
  request.on('end', () => {
    const req = JSON.parse(raw) as MessagesRequest;
    if (!req.model || !req.max_tokens || !req.messages?.length) {
      const error = {
        type: 'invalid_request_error',
        message: 'model, max_tokens and messages are required',
      };
      res
        .writeHead(400, { 'Content-Type': 'application/json' })
        .end(JSON.stringify({ type: 'error', error }));
      return;
    }
    const blocks = reply(req);
    if (req.stream) {
      void stream(res, req, blocks);
    } else {
      res
        .writeHead(200, { 'Content-Type': 'application/json' })
        .end(JSON.stringify(message(req, blocks)));
    }
  });
});

server.listen(Number(process.env.FAKE_ANTHROPIC_PORT ?? 8101), '127.0.0.1');
