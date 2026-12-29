"""Optional extensions to the same decision stream, only during self-directed play."""
from collections import deque

STYLES = ('baseline', 'timed', 'optional', 'inline', 'context')


class PlayPolicy:
    def __init__(self, style, instructions):
        if style not in STYLES:
            raise ValueError('Unknown play style')
        self.style = style
        self.timed = style != 'baseline'
        self.optional = style in ('optional', 'inline', 'context')
        self.inline = style in ('inline', 'context')
        parts = instructions.strip().split('\n\n')
        if self.timed and len(parts) != 4:
            raise ValueError('Expected four play instruction sections')
        self.parts = parts[:STYLES.index(style)]
        self.note = '\n'.join(self.parts)
        self.recent = deque(maxlen=12)

    def cue(self, *, learn=True):
        note = self.note if learn else '\n'.join(self.parts[:1] + self.parts[3:])
        if self.style != 'context':
            return note
        return note.format(recent='、'.join(self.recent) or 'なし', distinct=len(set(self.recent)))

    def extend(self, schema, learn):
        options = schema['properties']['do']['anyOf']
        for option in options:
            if option['properties']['kind']['const'] in ('act', 'skill'):
                option['properties']['next_think_after'] = {'type': 'integer', 'minimum': 1, 'maximum': 60}
                option['required'].append('next_think_after')
        if learn and self.optional:
            options.append({'type': 'object', 'properties': {'kind': {'const': 'reflect'}},
                            'required': ['kind'], 'additionalProperties': False})
        if learn and self.inline:
            schema['properties']['remember'] = {'type': 'string'}
            schema['required'].append('remember')
