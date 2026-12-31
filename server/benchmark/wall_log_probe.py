"""Non-acting, paired wall inferences. Requests live only until the comparison ends."""
import asyncio
import time

from .lab import fingerprint


class WallLogProbe:
    def __init__(self):
        self.pair = None

    def capture(self, client, request, event, schema):
        if self.pair or not event or 'log_view' not in event:
            return
        from world_facts import skill_fact
        original = event.copy()
        del original['log_view']
        short, full = skill_fact(event), skill_fact(original)
        messages = request['messages']
        last = messages[-1]
        text = last['content']
        if short == full or last['role'] != 'user' or text.count(short) != 1:
            return
        raw = dict(last, content=text.replace(short, full, 1))
        self.pair = (client, schema, request, dict(request, messages=[*messages[:-1], raw]))

    async def run(self, deadline, *, short_first=False):
        if not self.pair:
            return dict(status='no_echo')
        client, schema, short, full = self.pair
        self.pair = None
        rows = []
        variants = [('full', full), ('short', short)]
        if short_first:
            variants.reverse()
        for label, request in variants + variants[::-1]:
            if deadline - time.monotonic() < 10:
                return dict(status='budget', rows=rows)
            row = dict(view=label, request=fingerprint(request), chars=len(request['messages'][-1]['content']))
            rows.append(row)
            try:
                await asyncio.wait_for(measure(client, schema, request, row), timeout=10)
            except TimeoutError:
                row['timeout'] = True
                return dict(status='timeout', rows=rows)
        return dict(status='complete', prefix=fingerprint(short['messages'][:-1]), rows=rows)


async def measure(client, schema, request, row):
    import jsonschema
    import world_loop
    text = ''
    started = time.monotonic()

    def elapsed():
        return round(time.monotonic() - started, 4)

    stream = await client.chat.completions.create(**request)
    try:
        async for chunk in stream:
            usage = getattr(chunk, 'usage', None)
            if usage is not None:
                row.update(prompt_tokens=usage.prompt_tokens,
                           cached_tokens=getattr(getattr(usage, 'prompt_tokens_details', None), 'cached_tokens', None))
            if not chunk.choices or not chunk.choices[0].delta.content:
                continue
            if not text:
                row['first_content'] = elapsed()
            text += chunk.choices[0].delta.content
            if 'decision' not in row and world_loop.early_do(text, schema) is not None:
                row['decision'] = elapsed()
    finally:
        await stream.close()
    row['response'] = elapsed()
    try:
        decision = world_loop.decode(text, schema)['do']
    except (ValueError, KeyError, TypeError, jsonschema.ValidationError):
        row['invalid'] = True
        return
    row.setdefault('decision', elapsed())
    row['choice'] = decision['kind']
    if decision['kind'] == 'end':
        row['done'] = decision['outcome'] == 'done'
