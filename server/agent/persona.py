# -*- coding: utf-8 -*-
"""会話開始時に、TOML の指定に従って Markdown のプロンプトを読み込む。"""
import base64
import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path
import tomllib


DEFAULT_CONFIG = Path(__file__).resolve().parent / 'config' / 'persona.toml'


@dataclass(frozen=True)
class Persona:
    instructions: str
    self_instructions: str
    growth_instructions: str
    emotion_instructions: str
    greeting: str
    greeting_owner: str
    touch_instructions: str
    talk_quiet_instructions: str
    talk_quiet_turn_instructions: str
    talk_chatty_instructions: str
    presence_solo_instructions: str
    presence_close_instructions: str
    presence_public_instructions: str
    speaker_instructions: str
    owner_instructions: str
    notes_instructions: str
    relationship_instructions: str
    minutes_instructions: str
    minutes_live_instructions: str
    minutes_voice_instructions: str
    conversation_instructions: str
    research_instructions: str
    research_voice_instructions: str
    singing_voice_instructions: str
    singing_feedback: str
    mind_instructions: str
    mind_people_instructions: str
    tool_discovery_people_instructions: str
    mind_brief_instructions: str
    game_decide_instructions: str
    tool_decide_instructions: str
    tool_decide_state_instructions: str
    execution_instructions: str
    tool_discovery_instructions: str
    tasks_instructions: str
    game_instructions: str
    app_instructions: str
    image_voice_instructions: str
    image_caption_instructions: str
    comment_instructions: str
    stream_note: str
    # シエル自身の姿の絵（data URL。無ければ空）。心と小脳へ、会話の最初にいつも置く（mind.py の build）
    self_image: str = ''
    voice_warmup: str = ''
    # 固定の指示の最後（能力一覧のあと）に置く、返事の前提（agent.py）
    reply_frame: str = ''
    voice_first_sentence: str = ''
    stt_vocabulary: str = ''
    continuation_experiment: str = ''
    continuation_chunk_experiment: str = ''
    continuation_memo_experiment: str = ''
    # 思い出したこと（recall.py）の補足の見出しと、記憶に鍵を付ける係への指示
    recall_note: str = ''
    memory_keys_instructions: str = ''
    recall_mind_instructions: str = ''
    # 段階1（docs/conversation/speaking-motivation-ja.md）：記憶に加えて、話したいことと点も出す版
    recall_mind_ideas_instructions: str = ''
    # 段階3：返事を話し終えた番で、高い考えを自分から話すときの指示（speak_up.py。{idea} に考えが入る）
    idea_voice: str = ''
    thought_note: str = ''
    # 体の作業が終わったとき、シエルが次にどうするかを一つの決定で決める指示（game_decision.consider。{actions} に行動）
    work_end_instructions: str = ''
    # 新しい判断ループ（world_loop.py、再設計の段2）が世界APIで遊ぶときの指示。{docs} にゲームの説明書が入る
    world_loop_instructions: str = ''
    # 区切りの振り返り（world_reflect.md）と、博士の頼みが無い間に自分から遊ぶ合図（world_play.md）。段4
    world_reflect_note: str = ''
    # 博士ひとりの中核の記憶の、会話の終わりの振り返り（core_reflect.py。メモ・関係・好みを一度に）。段4
    core_reflect_instructions: str = ''
    world_play_note: str = ''
    world_autonomy: str = ''

    @property
    def fingerprint(self) -> str:
        """本文をログに残さず、読み込んだプロンプト一式を識別する。"""
        content = json.dumps(
            [self.instructions, self.self_instructions, self.growth_instructions, self.emotion_instructions, self.greeting, self.greeting_owner, self.touch_instructions,
             self.talk_quiet_instructions, self.talk_quiet_turn_instructions, self.talk_chatty_instructions,
             self.presence_solo_instructions, self.presence_close_instructions,
             self.presence_public_instructions, self.speaker_instructions, self.owner_instructions, self.notes_instructions,
             self.relationship_instructions, self.minutes_instructions, self.minutes_live_instructions,
             self.minutes_voice_instructions,
             self.conversation_instructions, self.research_instructions, self.research_voice_instructions,
             self.singing_voice_instructions, self.singing_feedback, self.mind_instructions, self.mind_people_instructions, self.tool_discovery_people_instructions,
             self.mind_brief_instructions, self.game_decide_instructions, self.tool_decide_instructions, self.tool_decide_state_instructions, self.tool_discovery_instructions, self.tasks_instructions,
             self.game_instructions, self.app_instructions, self.execution_instructions,
             self.image_voice_instructions, self.image_caption_instructions, self.comment_instructions, self.stream_note, self.voice_warmup, self.voice_first_sentence, self.stt_vocabulary, self.reply_frame, self.continuation_experiment, self.continuation_chunk_experiment, self.continuation_memo_experiment,
             self.recall_note, self.memory_keys_instructions, self.recall_mind_instructions, self.recall_mind_ideas_instructions, self.idea_voice, self.thought_note,
             self.work_end_instructions,
             self.world_loop_instructions, self.world_reflect_note, self.world_play_note, self.world_autonomy, self.core_reflect_instructions,
             hashlib.sha256(self.self_image.encode('ascii')).hexdigest()],
            ensure_ascii=False,
        )
        return hashlib.sha256(content.encode('utf-8')).hexdigest()


def load_persona() -> Persona:
    # 相対パスは起動ディレクトリではなく、このモジュールのディレクトリを基準にする。
    path = Path(os.environ.get('CIEL_PERSONA_CONFIG') or DEFAULT_CONFIG)
    if not path.is_absolute():
        path = DEFAULT_CONFIG.parent.parent / path
    try:
        with path.open('rb') as file:
            config = tomllib.load(file)
    except (OSError, UnicodeError, tomllib.TOMLDecodeError) as exc:
        raise ValueError(f'キャラクター設定を読み込めません: {path}: {exc}') from exc

    values = {}
    for key in ('instructions', 'self_instructions', 'growth_instructions', 'emotion_instructions', 'greeting', 'greeting_owner', 'touch_instructions',
                'talk_quiet_instructions', 'talk_quiet_turn_instructions', 'talk_chatty_instructions',
                'presence_solo_instructions', 'presence_close_instructions',
                'presence_public_instructions', 'speaker_instructions', 'owner_instructions', 'notes_instructions', 'relationship_instructions',
                'minutes_instructions', 'minutes_live_instructions', 'minutes_voice_instructions',
                'conversation_instructions',
                'research_instructions', 'research_voice_instructions', 'singing_voice_instructions', 'singing_feedback',
                'mind_instructions', 'mind_people_instructions', 'tool_discovery_people_instructions', 'mind_brief_instructions', 'game_decide_instructions', 'tool_decide_instructions', 'tool_decide_state_instructions', 'tool_discovery_instructions', 'tasks_instructions',
                'game_instructions', 'app_instructions', 'execution_instructions',
                'image_voice_instructions', 'image_caption_instructions', 'comment_instructions', 'stream_note', 'voice_warmup', 'voice_first_sentence', 'stt_vocabulary', 'reply_frame', 'continuation_experiment', 'continuation_chunk_experiment', 'continuation_memo_experiment', 'recall_note', 'memory_keys_instructions', 'recall_mind_instructions', 'recall_mind_ideas_instructions', 'idea_voice', 'thought_note', 'work_end_instructions', 'world_loop_instructions', 'world_reflect_note', 'world_play_note', 'core_reflect_instructions', 'world_autonomy'):
        file_key = f'{key}_file'
        if key == 'world_autonomy' and file_key not in config:
            continue
        value = config.get(file_key)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f'キャラクター設定 {path}: {file_key} には空でないファイルパスが必要です')
        prompt_path = Path(value)
        if not prompt_path.is_absolute():
            prompt_path = path.parent / prompt_path
        try:
            content = prompt_path.read_text(encoding='utf-8')
        except (OSError, UnicodeError) as exc:
            raise ValueError(f'プロンプトを読み込めません ({file_key}): {prompt_path}: {exc}') from exc
        if not content.strip():
            raise ValueError(f'プロンプトが空です ({file_key}): {prompt_path}')
        values[key] = content
    # シエル自身の姿の絵（任意）。長い辺 768 ほどの JPEG を置く。キャッシュで安く渡せるよう、毎回同じ中身にする
    image = config.get('self_image_file')
    if isinstance(image, str) and image.strip():
        image_path = Path(image) if Path(image).is_absolute() else path.parent / image
        try:
            data = image_path.read_bytes()
        except OSError as exc:
            raise ValueError(f'シエルの姿の絵を読み込めません (self_image_file): {image_path}: {exc}') from exc
        values['self_image'] = 'data:image/jpeg;base64,' + base64.b64encode(data).decode('ascii')
    return Persona(**values)
