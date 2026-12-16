"""Stream a single tool call or a final answer back to a real client."""

import json
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DONE = "devdoctor-pilot-complete"


def responses(name, args, num, text):
    base = {
        "id": f"resp_{num}",
        "object": "response",
        "status": "in_progress",
        "output": [],
        "model": "gpt-5",
    }
    yield dict(type="response.created", response=base)
    if name:
        item = dict(
            type="function_call",
            id=f"fc_{num}",
            call_id=f"call_{num}",
            name=name,
            arguments=json.dumps(args),
        )
    else:
        item = dict(
            type="message",
            id=f"msg_{num}",
            role="assistant",
            content=[{"type": "output_text", "text": text}],
        )
    yield dict(type="response.output_item.added", output_index=0, item=item)
    yield dict(type="response.output_item.done", output_index=0, item=item)
    yield dict(
        type="response.completed", response={**base, "status": "completed", "output": [item]}
    )


def messages(name, args, num, text):
    usage = dict(input_tokens=100, output_tokens=10)
    yield dict(
        type="message_start",
        message=dict(
            type="message",
            id=f"msg_{num}",
            role="assistant",
            model="claude-sonnet-4-6",
            content=[],
            stop_reason=None,
            usage=usage,
        ),
    )
    if name:
        block = dict(type="tool_use", id=f"toolu_{num}", name=name, input={})
        delta = dict(type="input_json_delta", partial_json=json.dumps(args))
    else:
        block = dict(type="text", text="")
        delta = dict(type="text_delta", text=text)
    yield dict(type="content_block_start", index=0, content_block=block)
    yield dict(type="content_block_delta", index=0, delta=delta)
    yield dict(type="content_block_stop", index=0)
    yield dict(
        type="message_delta",
        delta=dict(stop_reason="tool_use" if name else "end_turn", stop_sequence=None),
        usage=usage,
    )
    yield dict(type="message_stop")


@contextmanager
def local_model(dialogue):
    """Advance on tool turns only. Clients can also request titles or summaries."""
    errors = []
    turns = 0
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_POST(self):
            nonlocal turns
            try:
                size = int(self.headers["Content-Length"])
                assert 0 < size <= 2_000_000
                request = json.loads(self.rfile.read(size))
                name, args, answer, num = None, {}, DONE, 0
                if request.get("tools"):
                    with lock:
                        turns += 1
                        num = turns
                        name, args, answer = dialogue.send(request)
                encode = responses if self.path.endswith("/responses") else messages
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                for event in encode(name, args, num, answer):
                    line = f"event: {event['type']}\ndata: {json.dumps(event)}\n\n"
                    self.wfile.write(line.encode())
            except Exception as exc:
                errors.append(exc)
                self.send_error(400)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join()
    if errors:
        raise errors[0]
