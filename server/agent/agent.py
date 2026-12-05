# -*- coding: utf-8 -*-
"""シエルの会話サーバー（LiveKit Agents）。

LiveKit Cloud のルームにアプリが入ると、このプログラムが呼ばれてルームに入り、
アプリのマイク音声を OpenAI の音声会話モデルへ送り、シエルの声で返事をアプリへ返す。

シエルの声の作り方は環境変数 CIEL_VOICE で切り替える：
  irodori … 会話モデルには文字だけを作らせ、Irodori-TTS（server/tts-irodori）で 1 文ずつ読み上げる（既定）
  ciel    … 会話モデルの声を、声質変換サービス（server/voice-conversion、Seed-VC）で変換する
  openai  … 会話モデルの声のまま（比べるとき）

会話モデルは環境変数 CIEL_MODEL で切り替える：
  realtime（コードの既定）… OpenAI Realtime API（gpt-realtime 系）。2026-10-31 までの本番
  pipeline        … 音声検出 1 つ（silero）→ 話している途中から出る文字起こし → 区切りのモデル → 小脳と心（mind.py）
                    → Irodori。返事のたびに会話の記録から文脈を作る。本番・開発用の Compose はこれ
                    （仕組みは docs/conversation/conversation-pipeline-ja.md）
  gpt-live        … GPT-Live（全二重。利用権限が要る。irodori とは組み合わせない）

実行（開発）  python -m livekit.agents start agent.py --dev
必要な環境変数は .env.example を参照（秘密情報は .env に書き、Git に入れない）。
"""
import asyncio
import json
import logging
import os
import time
import uuid
from datetime import datetime

from dotenv import load_dotenv
load_dotenv()  # models.py を含む各モジュールが環境変数を読む前に設定する
from livekit import agents, rtc
from livekit.agents import Agent, AgentServer, AgentSession, JobContext, StopResponse, inference, llm
from livekit.agents.llm._provider_format.openai import to_fnc_ctx
from livekit.agents.voice.agent_session import SessionConnectOptions
from livekit.plugins import openai
from openai.types.realtime.audio_transcription import AudioTranscription
from openai.types.realtime.realtime_reasoning import RealtimeReasoning
from openai.types.realtime.realtime_audio_input_turn_detection import SemanticVad

import aizuchi
import board
import benchmark_contract
import clock
import debug_log
import diary
import eyes as eyes_
import emotion
import growth
import health
import interruptions
import irodori_tts
import errors
import activity as activity_
import app_env
import game_env
import goals
import game_decision
import world_voice
from tool_decision import ConversationDecision, ToolDecision, continuation_enabled, decision_rules
from capabilities import CapabilityCatalog
from session_mcp import SessionMCP
import mind
import minutes
import mode
import models
import speech_input
import mouth
import notes
import recall
import relationship
import singing
import soundcheck
import speaker_store
import speakers
import tools
import touch
import turns
import usage
import voice_conversion
import voice_preparation
import volume
import youtube_chat
from jst import JST

# 思い出すのにかけてよい時間（秒）。超えたら、その返事には思い出したことを添えない
RECALL_TIMEOUT = float(os.environ.get('CIEL_RECALL_TIMEOUT', '0.8'))
from conversation import Conversation
from conversation_recording import ConversationRecorder
from web_research import WebResearcher
from persona import load_persona

logger = logging.getLogger('ciel-agent')

# 待機させておく子プロセスの数（既定は CPU の数 = 24 で多すぎる。会話は 1 人ずつなので 2 で足りる）
# 状態確認の HTTP の口（既定 8081）。試験用の会話サーバーを同じマシンで動かすときは別の番号にする（bench_latency.py）
# 会話が終わってから後片付け（議事録の清書と送信・メモ・関係の書き直し）を待つ秒数。既定の 10 秒では、
# 議事録の清書（11〜18 秒）の途中で子プロセスが止められ、下書きもメモも失われた（2026-10-23）。
# 議事録は minutes.FLUSH_SECONDS で打ち切って、間に合わなければライブの一覧で下書きにする
server = AgentServer(num_idle_processes=2, port=int(os.environ.get('CIEL_AGENT_PORT', '8081')),
                     shutdown_process_timeout=90.0)
VOICE = os.environ.get('CIEL_VOICE', 'irodori')
# 会話モデル（realtime・pipeline・gpt-live）と、realtime のときのモデル名
MODEL = os.environ.get('CIEL_MODEL', 'realtime')
REALTIME_MODEL = os.environ.get('CIEL_REALTIME_MODEL', 'gpt-realtime-2.1-mini')
# GPT-Live は聞きながら話す全二重なので、返事の作らせ方を変えない（話者の識別も使わない）
REALTIME = MODEL == 'realtime'
# 文字起こし → 心 → 読み上げの組み立て。声は Irodori で作るので、irodori のときだけ
PIPELINE = MODEL == 'pipeline' and VOICE == 'irodori'
INPUT, STT_BACKEND = speech_input.settings(models.LOCAL_TEST)
if INPUT not in ('text', 'voice'):
    raise ValueError('CIEL_INPUT must be text or voice')
TEXT_ONLY = INPUT == 'text'
if (models.LOCAL_TEST or models.is_local('mind') or TEXT_ONLY or STT_BACKEND in ('vosk', 'whisper')) and not PIPELINE:
    raise ValueError('Local LLM / local STT / text input requires CIEL_MODEL=pipeline and CIEL_VOICE=irodori')
BENCHMARK = os.environ.get('CIEL_BENCHMARK') == '1'
if BENCHMARK and (not PIPELINE or not TEXT_ONLY or os.environ.get('CIEL_DB_URL')
                  or os.environ.get('CIEL_MINUTES_DISCORD_WEBHOOK')
                  or os.environ.get('CIEL_AGENT_NAME') != 'ciel-task-bench'
                  or os.environ.get('CIEL_GAMES', '').partition('=')[2] != 'http://127.0.0.1:8773/mcp'):
    raise ValueError('Benchmark requires dedicated agent / game, text pipeline and no persistent memory or webhook')
# 心の考える量（pipeline。none・minimal・low…）
MIND_REASONING = os.environ.get('CIEL_MIND_REASONING', 'none')
# 話し終えたと決めるまでの最短・最長の待ち（pipeline。秒）
# 最短 0.4 秒では、話の途中の 0.6 秒の息つぎで返事を始めては止められ、「わ」「は」だけが流れた（2026-10-30）。
# 話し方に合わせて待ちを変える（dynamic：その人の話の途中の間の長さを覚える）
ENDPOINT_MODE = os.environ.get('CIEL_ENDPOINT_MODE', 'dynamic')
ENDPOINT_MIN = float(os.environ.get('CIEL_ENDPOINT_MIN', '0.6'))
ENDPOINT_MAX = float(os.environ.get('CIEL_ENDPOINT_MAX', '1.5'))
# 返事を作る前に、聞く係が頼みを確かめ終えるのを待つ上限（ふだんは約 1 秒で終わる）
# 議事録の知らせは、相手がこの秒数だまってから言う（息つぎの間に言いかけて、続きの話で止められた。2026-10-30）
MINUTES_SETTLE = 1.2
# 話者の識別（speakers.py）は、文字から声を作る方式と Realtime API・pipeline のときだけ
SPEAKERS = VOICE == 'irodori' and (REALTIME or PIPELINE)
# 記憶の置き場所：text（中核の記憶のテキスト。core_memory.py。話す声はいつも博士、owner.py）か、
# postgres（以前の人の記録。声で人を見分ける、speakers.py）。再設計の段3で text を既定にした
MEMORY_BACKEND = os.environ.get('CIEL_MEMORY_BACKEND', 'text')


def world_instructions(persona, grown: str, memory: str) -> str:
    """段2の判断ループが声で遊ぶときの固定の指示：人格・感情の印・好み、遊び方（{docs} にゲームの説明書）、博士のこと、返事の前提"""
    parts = [persona.instructions + (persona.emotion_instructions if VOICE == 'irodori' else ''), persona.self_instructions,
             grown, persona.world_loop_instructions, memory, persona.reply_frame]
    return '\n\n'.join(p.strip('\n') for p in parts if p and p.strip())


def speaker_text(persona) -> str:
    """人と記憶の指示：博士ひとり（owner.md）か、声で人を見分ける（speakers.md）"""
    return persona.owner_instructions if MEMORY_BACKEND == 'text' else persona.speaker_instructions
# Realtime API の雑音除去（make_model）
NOISE_REDUCTION = os.environ.get('CIEL_NOISE_REDUCTION', 'far_field')
# 話し終わりの判定の早さ（semantic_vad の eagerness：low・medium・high・auto）
EAGERNESS = os.environ.get('CIEL_EAGERNESS', 'medium')
# 返事の前に考える量（minimal・low・medium・high。空ならモデルの既定）
REASONING = os.environ.get('CIEL_REASONING', 'minimal')
# 返事の声ができるまでの相づち（aizuchi.py）。0 で流さない
AIZUCHI = VOICE == 'irodori' and os.environ.get('CIEL_AIZUCHI', '1') != '0'
# あいさつの前に、アプリの端末の hello（持ち主が誰か）を待つ秒数
OWNER_WAIT = float(os.environ.get('CIEL_OWNER_WAIT', '2.5'))
# 相手が長く話している途中の息つぎにも相づちを打つか（turns.py）。0 で打たない
NOD = os.environ.get('CIEL_NOD', '1') != '0'
# シエルが話している途中の短い声（咳・相づち）では止めない（interruptions.py。CIEL_INTERRUPT_SECONDS=0 で以前のやり方）
INTERRUPT_GATE = REALTIME and interruptions.CONFIRM_SECONDS > 0


def transcription(names: list[str]) -> AudioTranscription:
    """相手の発言の文字起こし（メモの元になる）。日本語と、よく出る名前のヒントを渡す。
    ヒントが無いと「シエル」が「CL」「チエル」「スチール」などになった（2026-10-16、合成音声で 3 文中 2 文。ヒントありは 3 文とも正しい）"""
    hint = '、'.join(dict.fromkeys(['シエル', *names]))[:400]
    return AudioTranscription(model='gpt-4o-mini-transcribe', language='ja',
                              prompt=f'AI キャラクター「シエル」との会話。出てくる名前：{hint}')


def make_model(names: list[str] | None = None):
    voice = os.environ.get('CIEL_OPENAI_VOICE', 'marin')
    if PIPELINE:
        return openai.LLM(**models.reply_options(MIND_REASONING))
    if not REALTIME:
        return openai.realtime.GPTLiveModel(voice=voice)
    return openai.realtime.RealtimeModel(
        model=REALTIME_MODEL,
        voice=voice,
        # irodori：声は Irodori-TTS で作るので、会話モデルには文字だけを作らせる（音声の出力の料金もかからない）
        modalities=['text'] if VOICE == 'irodori' else ['text', 'audio'],
        # 話し終わりの判定と割り込みは今までどおり会話モデルの側（LiveKit の既定と同じ semantic_vad）。
        # 返事は自動で作らせず、turns.py が作らせる（多人数のとき、話者の 1 行を先に足すため）
        turn_detection=SemanticVad(type='semantic_vad', eagerness=EAGERNESS, create_response=False,
                                  # 話し始めで返事を取り消さない。止めるかは interruptions.py が決める
                                  interrupt_response=not INTERRUPT_GATE),
        # 返事の前に考える量。既定のままだと毎回 70 トークンほど考えてから書き始め、0.6 秒ほど遅れた（2026-10-17）
        reasoning=RealtimeReasoning(effort=REASONING) if REASONING else None,
        # 相手の発言の文字起こし：日本語と、シエル・覚えている人の名前をヒントにする
        input_audio_transcription=transcription(names or []),
        # 雑音除去（生活音で「話し始めた」と判定され、シエルの話が止まるのを減らす）。
        # far_field … 少し離れた PC のマイク（既定）、near_field … ヘッドセット、off … 使わない
        input_audio_noise_reduction=None if NOISE_REDUCTION == 'off' else NOISE_REDUCTION,
    )


def make_pipeline(names: list[str], *, vocabulary=None) -> dict:
    """pipeline の部品（AgentSession に渡す）。音声検出は 1 つにして、文字起こしの区切りにも同じ設定を使う"""
    if TEXT_ONLY:
        return {'turn_detection': 'manual'}
    vad = inference.VAD()
    if STT_BACKEND in ('vosk', 'whisper'):
        stt = speech_input.local_stt(vad=vad, names=names, vocabulary=vocabulary)
    else:
        hint = '、'.join(dict.fromkeys(['シエル', *names]))[:400]
        model = models.model('stt')
        # gpt-realtime-whisper は名前のヒント（prompt）を受け付けない（渡すと会話が止まった。2026-10-30）。
        # gpt-live-transcribe は keywords で名前を渡せる。そのほかのモデルは prompt で渡す
        if model == 'gpt-live-transcribe':
            # 名前と、聞く係が拾う言葉（gpt-realtime-whisper では「シエル」が「シェル」、「議事録」が「二次録」になった）
            hints = {'keywords': ['シエル', '議事録', *names][:30]}
        elif model == 'gpt-realtime-whisper':
            hints = {}
        else:
            hints = {'prompt': f'AI キャラクター「シエル」との会話。出てくる名前：{hint}'}
        stt = openai.STT(model=model, language='ja', vad=vad, **hints)
    return {'vad': vad, 'stt': stt,
            # 区切り：声の調子から話し終えたかを見るモデル（手元で動く小さい版。日本語に対応）
            'turn_handling': {'turn_detection': inference.TurnDetector(version='v1-mini'),
                              # 話し終えたと決めるまでの待ち。既定（最短 0.5・最長 3 秒）では、区切りのモデルが日本語の
                              # 合成音声に自信を持てず、話し終わりから約 2.25 秒待っていた（2026-10-30、bench_compare.py）
                              'endpointing': {'mode': ENDPOINT_MODE, 'min_delay': ENDPOINT_MIN, 'max_delay': ENDPOINT_MAX},
                              # 話し終えたと決まる前から、返事の文に加えて声も作り始める
                              'preemptive_generation': {'preemptive_tts': True},
                              # シエルが話している途中の短い声（咳・相づち）では止めない（interruptions.py と同じ秒数）
                              'interruption': {'mode': 'vad', 'min_duration': interruptions.CONFIRM_SECONDS or 0.5}}}


class Ciel(Agent):
    def __init__(self, grown: str = '', game=None) -> None:
        persona = load_persona()
        self.persona = persona
        self.capabilities = CapabilityCatalog(tools.MODULES) if PIPELINE else None
        if self.capabilities is not None and MEMORY_BACKEND == 'text':
            # 博士ひとり：名前の登録・人違い・同意の道具は出さない（owner.py）
            self.capabilities.hidden = {t.id for t in tools.people.TOOLS} | {tools.memory.agree_to_notes.id}
        self.service_tools = list(tools.TOOLS)
        if self.capabilities is not None:
            bridge = self.service_bridge = SessionMCP(self.capabilities)
            # Game work already uses the external game MCP; avoid a second transport.
            self.service_tools = [t if t in tools.goals.TOOLS or t in tools.clock.TOOLS else bridge.wrap(t)
                                  for t in tools.TOOLS] + [self.capabilities.loader, self.capabilities.executor]
            tools.ENV_FROM_COMMENTS[self.capabilities.loader.id] = True
            tools.ENV_FROM_COMMENTS[self.capabilities.executor.id] = True
            self.capabilities.instructions = {
                'memory': speaker_text(persona),
                'minutes': persona.minutes_voice_instructions,
                'conversation': persona.conversation_instructions,
                'research': persona.research_voice_instructions,
                'karaoke': persona.singing_voice_instructions,
                'app': persona.app_instructions,
                'game': '\n\n'.join(p for p in (persona.game_instructions, getattr(game, 'instructions', '')) if p),
            }
            if game is not None:
                self.capabilities.bind_external(game.tools, "game")
        self.grown = grown   # 出来事から育った好み（growth.context。会話の始めに DB から読む）
        # 博士について覚えていることと関係（owner.py の session_memory。会話の始めに一度読み、固定の指示に置く）。
        # {ひとり・身近な人か: 文}。毎回の返事の後ろに置くと、そのたびに計算し直して返事が遅れた（段3の測定）
        self.owner_memory: dict[bool, str] = {}
        self._conversation_prefix_prepared = False
        self.game = game     # game_env.GameEnv（会話の始めにつないだゲームの環境。無ければ None）
        # 道具（tools/）は、会話モデルが必要なときに呼ぶ。使い方は config/prompts/ で教える
        # ゲームの道具（体・見る・知識）は、ゲームの環境が出したものを足す。渡すかは心が決める（mind.py の tools_for）
        super().__init__(instructions=self.instructions_for('normal', 'solo'),
                         tools=self.service_tools + (list(game.tools) if game is not None else []))
        self.events = emotion.ExpressionEvents()
        self.volume = volume.VoiceVolume()   # 設定画面で選んだ声の大きさ（volume.py）
        self.aizuchi = aizuchi.Backchannel(self.volume)   # 返事の声ができるまでの相づち（aizuchi.py）
        self.preamble = emotion.PreambleCut()   # 道具を呼んだ返事の前置きを止める（歌・議事録の道具が頼む）
        self.mind: mind.Mind | None = None      # pipeline の心（entrypoint がつなぐ）
        self.style = None                        # mode.ConversationStyle（pipeline の小脳の指示を選ぶ）
        self.replies = None                      # turns.TurnReplies（pipeline で、返事の前に話者を決める）
        self.recall = None                       # recall.Recall（関連性で思い出す。DB があるときだけ）
        self.mind_recall = None                  # recall.MindRecall（心が見極めた記憶と思ったこと。次の返事に 1 回）
        self.speak_up = None                     # speak_up.SpeakUp（高い考えを、返事を話し終えた番で自分から話す）
        self.activity = None                     # activity.Activity（いまのシエル。アプリの「いま」の札）

    async def on_user_turn_completed(self, turn_ctx, new_message) -> None:
        """pipeline：相手が話し終えた。長く話したなら相づちを流す。発言（LiveKit の会話）は書き換えない
        （書き換えると、先に作った返事が捨てられる。話者の 1 行は llm_node で、送る会話にだけ置く）"""
        if PIPELINE and self.replies is not None and not self.replies.pipeline_end_turn():
            raise StopResponse()

    def llm_node(self, chat_ctx, tools, model_settings):
        if not PIPELINE or self.mind is None:
            return Agent.default.llm_node(self, chat_ctx, tools, model_settings)
        return self._tracked(self._pipeline_llm(chat_ctx, tools, model_settings))

    @staticmethod
    async def _tracked(stream):
        """返事を作っている間を inference_activity に知らせる（話している間に送る裏の推論が、返事の生成と重ならないように）"""
        import inference_activity
        with inference_activity.activity.replying():
            async for chunk in stream:
                yield chunk

    async def _conversation_node(self, ctx, functions, settings, *, source=None):
        if not hasattr(self, 'conversation_decision'):
            self.conversation_decision = ConversationDecision()
        async for chunk in self.conversation_decision.node(self, ctx, functions, settings, source=source):
            yield chunk

    async def _recall_for(self, chat_ctx) -> str | None:
        """今の話から思い出したこと（recall.py）。今回の相手の発言、無ければ最後の出来事を問いにする。
        返事を遅らせないよう、時間の上限を超えたら添えない"""
        if self.recall is None:
            return None
        query = mind._user_text(mind._tail(list(chat_ctx.items)))
        history = getattr(self.session.userdata, 'history', None)
        if not query and history is not None:
            last = next((t for t in reversed(history.turns) if t.role in ('user', 'event') and t.text), None)
            query = mind._event_fact(last.text) if last is not None else ''
        situation = self.recall_situation()
        try:
            items = await asyncio.wait_for(self.recall.for_turn(query, situation), RECALL_TIMEOUT)
        except Exception as e:
            logger.info('思い出せない：%s', type(e).__name__)
            items = []
        # システム2：心が前の静かな間に見極めた記憶と、思ったこと（recall.MindRecall。1 回だけ）
        thought = idea = None
        if self.mind_recall is not None and history is not None:
            since = lambda turn: sum(1 for t in history.between(turn) if t.role == 'user' and t.text)
            thought = self.mind_recall.take(situation, history.last_id, since)
            # 段階2（docs/conversation/speaking-motivation-ja.md）：心が話したいと思ったこと（中くらいより上）も 1 回置く
            idea = self.mind_recall.take_idea(situation, since)
        if thought is not None:
            seen = {r.id for r in items}
            extra = [r for r in thought.items if r.id not in seen]
            self.recall.shown(r.id for r in extra)
            items = items + extra
        debug_log.record('recall_turn', fast=len(items) - (len(extra) if thought is not None else 0),
                         mind=len(extra) if thought is not None else 0, thought=bool(thought is not None and thought.text),
                         mind_age_s=round(self.mind_recall.monotonic() - thought.at, 1) if thought is not None else None,
                         idea=idea.text if idea is not None else None, idea_kind=idea.kind if idea is not None else None,
                         idea_level=round(idea.level, 2) if idea is not None else None,
                         idea_age_s=round(self.mind_recall.monotonic() - idea.at, 1) if idea is not None else None)
        parts = [recall.context(items, datetime.now(JST), self.persona.recall_note)]
        lines = list(dict.fromkeys(x for x in (thought.text if thought is not None else '',
                                               idea.text if idea is not None else '') if x))
        if lines:
            parts.append(self.persona.thought_note.strip() + '\n' + '\n'.join(lines))
        return '\n\n'.join(p for p in parts if p) or None

    def recall_situation(self) -> recall.Situation:
        """思い出すときの場（公開範囲・本人・ワールド）。システム1 と 2 で同じものを使う"""
        style, book, game = self.style, self.session.userdata.book, getattr(self, 'game', None)
        return recall.Situation(presence=style.presence if style else 'solo',
                                person_id=book.recall_person() if book is not None else None,
                                world=game.world if game is not None else None)

    async def _pipeline_llm(self, chat_ctx, tools, model_settings):
        """pipeline：返事を作るかをコードで決め（mind.py の route）、心の返事を流す。ゲーム中の持ち主の発言は、
        心と同じ固定の指示・道具の一覧・履歴で、先に話すこととすることを一つの決定にする（game_decision.py）"""
        readiness = getattr(self, 'voice_readiness', None)
        validated = await voice_preparation.validate(readiness)
        if validated is not readiness:
            self.voice_readiness = validated
            debug_log.record('voice_ready_invalidated', reason=validated['reason'])
            ctx = agents.get_job_context(required=False)
            if ctx is not None:
                await ctx.room.local_participant.publish_data(json.dumps(validated), reliable=True, topic='ciel.event')
        turn_started = time.monotonic()
        turn = await self.replies.pipeline_turn() if self.replies is not None else {}
        turn['recall'] = await self._recall_for(chat_ctx)
        debug_log.record('voice_turn_prepare', speech_id=getattr(self.session.current_speech, 'id', None),
                         ms=round((time.monotonic()-turn_started)*1000, 2))
        who = self.mind.route(chat_ctx, turn)
        work = self.mind.goals
        speech_id = getattr(self.session.current_speech, 'id', None)
        voice = getattr(self.session.userdata, 'mouth', None)
        reactions = getattr(voice, 'reactions', None)
        reaction = reactions.current() if reactions else None
        if reactions and not reactions.allowed(speech_id):
            return
        if who == 'skip':
            return
        # One conversation: the same fixed instructions, tools and history for every reply and for the decision.
        ctx, fns = self.mind.build(chat_ctx, turn=turn), self.mind.tools_for(chat_ctx, tools)
        if self.capabilities is not None:
            state = self.session.userdata
            self.capabilities.disabled = {name for name, ready in (
                ('memory', state.book is not None), ('karaoke', state.song is not None),
                ('research', state.researcher is not None),
                ('minutes', state.minutes is not None),
                ('conversation', state.history is not None)) if not ready}
            fns = self.capabilities.select(fns)
            self.capabilities.retain_context(ctx)
            self.capabilities.moving = set(self.mind.one_call_tools())
            style = self.style
            index = next((i for i, item in enumerate(ctx.items) if getattr(item, 'role', None) == 'system'), None)
            instructions = llm.ChatMessage(role='system', content=[self.instructions_for(
                style.talk if style else 'normal', style.presence if style else 'solo')
                + '\n\n' + self.capabilities.summary()
                # How a reply's decision is written: the same for the conversation, so before the history (tool_decision.py)
                + '\n\n' + decision_rules(self.persona, continuation_enabled(self))
                # Last in the fixed prefix: what a reply is. Earlier positions did not reduce annotations.
                + '\n\n' + self.persona.reply_frame])
            if index is None:
                ctx.items.insert(0, instructions)
            else:
                ctx.items[index] = instructions
            # Keep the catalog before changing turn notes. Startup preparation
            # now includes this same authorized catalog as the real request.
            debug_log.record('capability_exposure', loaded=list(self.capabilities.loaded),
                             eligible=len(self.capabilities.allowed), exposed=len(fns))
        if (self.mind.reply_origin == 'greeting' and not self._conversation_prefix_prepared
                and models.is_local('mind') and os.environ.get('CIEL_VOICE_FAST', '1') == '1'):
            fixed = next((item.text_content for item in ctx.items if getattr(item, 'role', None) == 'system'), '')
            await voice_preparation.prepare_conversation_prefix(fixed, fns, self.persona.voice_warmup)
            self._conversation_prefix_prepared = True
        if models.is_local('mind'):
            ctx = mind.local_context(ctx, source=chat_ctx)
        # Shown but not run this time (mind.refused_now); a call to them is dropped like an ungiven tool.
        refused = self.mind.refused_now(chat_ctx)
        decision = getattr(self, 'game_decision', None)
        if (decision is not None and decision.supported() and self.mind.reply_origin == 'work_end'
                and self.persona.work_end_instructions):
            # 体の作業が終わった：次にどうするかを、話すことと動くことの一つの決定で決める（続きを自分で始める）
            result = await decision.consider(ctx.to_provider_format('openai')[0],
                                             to_fnc_ctx(llm.ToolContext(fns), strict=True),
                                             self.persona.work_end_instructions, game=self._game_text())
            debug_log.record('work_end_decision', status=result['status'], acted=result['acted'],
                             speaks=bool(result['say']))
            if result['say']:
                yield result['say']
            return
        if (decision is not None and decision.supported() and self.mind.is_owner() and not self.mind.from_comment
                and self.mind.reply_origin == 'reply'):
            tail = mind._tail(list(chat_ctx.items))
            user_item = next((i for i in reversed(tail) if getattr(i, 'role', None) == 'user'), None)
            if user_item is not None and not any(getattr(i, 'type', '') == 'function_call_output' for i in tail):
                # One decision: what to say and what to do (game_decision.py). It gets this reply's request as is;
                # the game's instructions go with its actions after the conversation (they say which capability does what).
                # This route can return without entering the normal conversation loop.
                # Retire its previous state; game progress is reported separately.
                if controller := getattr(self, 'conversation_decision', None):
                    controller.handoff()
                reply = await decision.handle(user_item, ctx.to_provider_format('openai')[0],
                                              to_fnc_ctx(llm.ToolContext(fns), strict=True), note=self._game_text())
                if reply is not None:
                    yield reply
                    self._replied(str(reply))   # ゲーム中の返事も、心が読んでから考える
                    return
                # The decision chose not to act; the conversation model answers in words.
                refused |= self.mind.one_call_tools()
        who = 'mind'
        if self.activity is not None:
            self.activity.thinking(who, self.mind.reply_origin)
        # デバッグ用の会話ログ：作った文と道具の呼び出しを、最後まで作れたか（done）と一緒に残す。返事が声にも記録にも
        # ならなかったとき（止められた直後の返事）や、話す番で心が黙ったか（[silent]）を、speech・item と見比べる
        speech = getattr(self.session.current_speech, 'id', None)
        text, calls, blocked, done = [], [], [], False
        taken: list[str] = []   # この返事で通した道具（体を動かす道具は 1 つだけ。mind.one_body_call）
        request_id, generation_started = uuid.uuid4().hex, time.monotonic()
        expired = False
        first_delta = True
        import inference_trace
        trace_token = inference_trace.correlation.set(dict(request_id=request_id, speech_id=speech, role=who))
        debug_log.record('model_request', role=who, id=request_id, model=models.model('mind'),
                         reaction_id=reaction.key[-1] if reaction else None, speech_id=speech)
        source = self._conversation_node(ctx, fns, model_settings, source=chat_ctx)
        idea = self.mind.reply_origin == 'idea' and self.speak_up is not None
        if idea:   # 自分から話す返事：文を作り切ってから、返事を話し終えて相手が話し始めない番まで待つ（speak_up.py）
            source = self.speak_up.hold(source)
        try:
            async for chunk in source:
                if reactions and not reactions.allowed(speech_id):
                    expired = True
                    break
                # 渡していない道具の呼び出しは通さない（コメントから使えない道具など。mind.py の only_given）
                chunk, dropped = mind.only_given(chunk, fns, refused,
                                                 target=self.capabilities.target if self.capabilities else None)
                if dropped:
                    logger.warning('心：渡していない道具の呼び出しを止めた %s', dropped)
                    blocked += dropped
                if chunk is None:
                    continue
                chunk, dropped = mind.one_body_call(chunk, taken, self.mind.one_call_tools(),
                    target=self.capabilities.target if self.capabilities else None)
                if dropped:
                    logger.info('心：体を動かす道具は 1 つだけ通した（止めた：%s）', dropped)
                    blocked += dropped
                if chunk is None:
                    continue
                delta = chunk if isinstance(chunk, str) else getattr(chunk, 'delta', None)
                content = delta if isinstance(delta, str) else getattr(delta, 'content', None)
                if content and first_delta:
                    first_delta = False
                    debug_log.record('voice_first_delta', id=request_id, speech_id=speech,
                                     ms=round((time.monotonic()-generation_started)*1000, 2))
                if isinstance(delta, str):
                    text.append(delta)
                elif delta is not None:
                    text.append(delta.content or '')
                    calls += [self.capabilities.target(c) if self.capabilities else c.name for c in delta.tool_calls or []]
                    if self.activity is not None:   # 結果が返るまで「呼んでいる」（function_tools_executed で消える）
                        for c in delta.tool_calls or []:
                            self.activity.call_started(c.call_id, self.capabilities.target(c) if self.capabilities else c.name)
                yield chunk
            done = not expired
        except agents.APIError as exc:
            debug_log.record('model_error', id=request_id, error=type(exc).__name__,
                             status_code=getattr(exc, 'status_code', None))
            raise
        finally:
            inference_trace.correlation.reset(trace_token)
            debug_log.record('model_response', id=request_id, role=who, seconds=round(time.monotonic()-generation_started,3))
            debug_log.record('mind_output', who=who, speech=speech, text=''.join(text), tools=calls, done=done,
                             tools_given=len(fns), blocked=blocked)
            if not idea and done:
                self._replied(''.join(text))
            try:
                self.mind.after_reply(done)
            except Exception:
                logger.exception('心：返事のあとの処理に失敗')

    def _replied(self, text: str) -> None:
        """返事を作り終えた。話す考えが返事と重ならないかを見るのと、心が返事を読んでから考えるのに渡す"""
        if self.speak_up is not None:
            self.speak_up.replied(text)
        if (self.mind_recall is not None and self.mind.reply_origin == 'reply'
                and (history := getattr(self.session.userdata, 'history', None)) is not None):
            # 心は、この返事を読んでから話したいことを考える（返事と食い違わない・同じことを言わない）
            answered = next((x.id for x in reversed(history.turns) if x.role == 'user' and x.text), None)
            if answered is not None:
                self.mind_recall.replied(answered, text)

    def _game_text(self) -> str:
        """ゲームで遊ぶときの指示：どのゲームでも同じシエルの振る舞い（game.md）と、ゲームの遊び方（MCP の prompt play）"""
        game = getattr(self, 'game', None)
        if not PIPELINE or game is None or not game.profile:
            return ''
        return '\n\n'.join(t.strip('\n') for t in (self.persona.game_instructions, game.instructions) if t)

    def _presence_text(self, presence: str) -> str:
        """その場にいる人（presence_*.md、覚えていることの出し方）"""
        p = self.persona
        return {'solo': p.presence_solo_instructions, 'close': p.presence_close_instructions,
                'public': p.presence_public_instructions}[presence]

    def _talk_text(self, talk: str) -> str:
        """おしゃべり度（ひかえめ talk_quiet.md・おしゃべり talk_chatty.md。ふつうは空）"""
        p = self.persona
        return {'quiet': p.talk_quiet_instructions, 'chatty': p.talk_chatty_instructions}.get(talk, '')

    def instructions_for(self, talk: str, presence: str, *, execution: bool = False) -> str:
        """会話のしかた（mode.py）ごとの指示。その場にいる人（presence_*.md、覚えていることの出し方）と、
        おしゃべり度（ひかえめ talk_quiet.md・おしゃべり talk_chatty.md。ふつうは足さない）を最後に足す。"""
        p = self.persona
        if execution:
            # Identity and permitted context are shared; speech formatting and
            # voice turn-taking do not govern an external action response.
            return '\n\n'.join(t for t in (p.instructions,p.self_instructions,self.grown,
                                           self._presence_text(presence)) if t)
        parts = [p.instructions + (p.emotion_instructions if VOICE == 'irodori' else ''),
                 p.self_instructions,    # シエル自身の好み・苦手・こだわり（ciel_self.md）
                 self.grown,             # 出来事から育った好み（growth.py）
                 p.touch_instructions]   # 画面のタッチへの反応（touch.py）
        # Domain instructions travel in discovery results, never rewrite the fixed prefix.
        loaded = set() if self.capabilities is not None else None
        if PIPELINE:
            parts.append(p.mind_instructions)
            if models.LOCAL_TEST and os.environ.get('CIEL_VOICE_FAST', '1') == '1':
                parts.append(p.voice_first_sentence)
        if SPEAKERS and (loaded is None or 'memory' in loaded):
            parts.append(speaker_text(p))
        for service, prompt in [('minutes', p.minutes_voice_instructions),
                                ('conversation', p.conversation_instructions),
                                ('research', p.research_voice_instructions)]:
            if loaded is None or service in loaded:
                parts.append(prompt)
        if self.capabilities is not None:
            parts.append(p.tool_discovery_instructions)
        if PIPELINE:
            parts.append(p.tasks_instructions)   # 付箋の一覧「[今のタスク]」の読み方（board.py）
            if loaded is None or 'app' in loaded:
                parts.append(p.app_instructions)     # アプリの道具（app_env.py。アプリが出せる道具だけが渡る）
            if self._game_text() and (loaded is None or 'game' in loaded):
                parts.append(self._game_text())   # ゲームで一緒に遊ぶ（game_env.py。ゲームの環境へつなげたときだけ）
            parts.append(p.image_voice_instructions)     # 見せてもらった画像（eyes.py）
        if VOICE == 'irodori' and (loaded is None or 'karaoke' in loaded):
            parts.append(p.singing_voice_instructions)   # 歌を聴く（singing.py。感想の言い方は聴き終えたときに渡す）
        if SPEAKERS:
            parts.append(self._presence_text(presence))
            if self.owner_memory.get(presence in ('solo', 'close')):
                parts.append(self.owner_memory[presence in ('solo', 'close')])
        if self._talk_text(talk):
            parts.append(self._talk_text(talk))
        # 1 つずつ、前の末尾の改行を落として空行 1 つでつなぐ（最後の本文の末尾はそのまま）
        instructions = parts[0]
        for part in parts[1:]:
            instructions = instructions.rstrip('\n') + '\n\n' + part
        return instructions

    def tts_node(self, text, model_settings):
        # 1 文ずつ、感情の印に合わせた声で読み上げ、Unity へ表情を送る（emotion.py）。
        # ひかえめのときに黙ると決めた返事（[silent]）は読み上げない（mode.py）
        if VOICE == 'irodori':
            speech = self.session.current_speech
            speech_id = speech.id if speech is not None else None
            return self._reaction_audio(self.volume.apply(emotion.tts_node(mode.drop_silent(text), self.events, self.aizuchi,
                                                      stop=lambda spoken: self.preamble.stop(speech_id, spoken), speech_id=speech_id)), speech_id)
        return self.volume.apply(Agent.default.tts_node(self, text, model_settings))

    async def _reaction_audio(self, stream, speech_id):
        voice = getattr(self.session.userdata, 'mouth', None)
        reactions = getattr(voice, 'reactions', None)
        try:
            async for frame in stream:
                if reactions and not reactions.allowed(speech_id):
                    return
                yield frame
        finally:
            close = getattr(stream, 'aclose', None)
            if close is not None:
                await close()

    def transcription_node(self, text, model_settings):
        if VOICE == 'irodori':
            return emotion.transcription_node(mode.drop_silent(text))
        return Agent.default.transcription_node(self, text, model_settings)

    def realtime_audio_output_node(self, audio, model_settings):
        if VOICE == 'ciel':
            return self.volume.apply(voice_conversion.convert(audio))
        return self.volume.apply(Agent.default.realtime_audio_output_node(self, audio, model_settings))


# 名前を付けると、その名前で呼んだ部屋にだけ入る（試験用の会話サーバー。bench_latency.py）。本番は空のまま
@server.rtc_session(agent_name=os.environ.get('CIEL_AGENT_NAME', ''))
async def entrypoint(ctx: JobContext) -> None:
    benchmark_trial = (benchmark_contract.validate(ctx.job.metadata, models.BACKEND, os.environ.get('CIEL_BENCH_MODEL_ID'))
                       if BENCHMARK else None)
    logger.info('room=%s に入ります（声：%s、LLM：%s、入力：%s）', ctx.room.name, VOICE, models.BACKEND, INPUT)
    # デバッグ用の会話ログ（debug_log.py）。ふだんは残さない。入れているときだけ、この会話のファイルを作る
    debug_log.start(ctx.room.name, model=MODEL, realtime_model=REALTIME_MODEL if REALTIME else None, voice=VOICE,
                    benchmark=BENCHMARK, backend=models.BACKEND, input=INPUT,
                    benchmark_model_id=os.environ.get('CIEL_BENCH_MODEL_ID'),
                    benchmark_trial=benchmark_trial,
                    role_models={role: models.model(role) for role in models.ROLES}, mind_reasoning=MIND_REASONING,
                    **({'mind_model': models.model('mind'), 'stt_model': models.model('stt')} if PIPELINE else {}))
    # 返事は turns.py が作らせるので、LiveKit の側でも自動で返事をしない（manual）
    # 話者の識別（speakers.py）。覚えている人は DB から読む（つなげなければ、この会話の間だけ覚える）
    if MEMORY_BACKEND == 'postgres':
        store = await speaker_store.Store.open() if SPEAKERS else None
        book = speakers.SpeakerBook(store) if SPEAKERS else None
    else:
        import core_memory
        import owner
        store = await core_memory.TextStore.open() if SPEAKERS else None
        book = owner.OwnerBook(store) if SPEAKERS else None
    if book is not None:
        await book.load()
    # シエル自身に本当にあった出来事（diary.py）。好みが育つ材料にする（growth.py）
    ciel_diary = diary.Diary(store)
    await ciel_diary.load()
    # 関連性で思い出す（recall.py）。埋め込みモデルは裏で読み込んでおく（初めの返事を待たせない）
    embedder = recall.make_embedder() if store is not None else None
    if embedder is not None:
        asyncio.create_task(embedder.warm())
    # 出来事から育った好み（growth.py）。芯の好みのあとに、会話モデルと内なる考えへ渡す
    grown = []
    if store is not None:
        try:
            grown = await store.ciel_likes()
        except Exception as e:
            logger.warning('育った好みを読めない: %s', type(e).__name__)
    names = [k.name for k in book.known][:30] if book is not None else []   # 文字起こしのヒント（覚えている人の名前）
    import speech_vocabulary
    game = None
    session = AgentSession(llm=make_model(names), tts=irodori_tts.make() if VOICE == 'irodori' else None,
                           **({'conn_options': SessionConnectOptions(
                               llm_conn_options=agents.APIConnectOptions(timeout=models.LOCAL_TIMEOUT, max_retry=0))}
                              if models.is_local('mind') else {}),
                           **(make_pipeline(names, vocabulary=lambda: speech_vocabulary.game_terms(game)) if PIPELINE else
                              {'turn_detection': 'manual' if REALTIME else agents.NOT_GIVEN}),
                           # 読み上げる前の文字の変換は、絵文字を外すだけにする。既定の filter_markdown は、返事の頭の
                           # 感情の印「[happy]」をリンクの書きかけとみなし、返事を最後まで書き終えるまで読み上げに渡さなかった
                           # （2026-10-22、bench_latency.py。印は emotion.py が読み取って外す）
                           tts_text_transforms=['filter_emoji'], max_tool_steps=ToolDecision.MAX_STEPS,
                           userdata=tools.State(book=book))   # 道具（tools/）から使う会話の状態
    # ゲームの環境（game_env.py。MCP）。会話の始めにつなぎ、道具と遊び方の指示を読む（指示は会話の中で変えない）。
    # 体を受け持つのは、アプリの設定でオンにしてから。つなげなければ、ゲームの道具は無しで続ける
    # 世界API（CIEL_WORLD_URL）があるときは、MCP のゲームの環境を使わず、段2の判断ループで遊ぶ（world_voice.py）
    game = game_env.from_env() if PIPELINE and not world_voice.world_url() else None
    if game is not None and not await game.prepare():
        await game.close()
        game = None
    if game is not None:
        tools.ENV_FROM_COMMENTS.update(game.from_comments())
    agent = Ciel(growth.context(grown), game=game)
    if book is not None and hasattr(book, 'session_memory'):
        agent.owner_memory = await book.session_memory()   # 博士ひとりの帳簿：覚えていることを固定の指示へ（owner.py）
    session.userdata.preamble = agent.preamble
    # シエルを話させる入り口は 1 つ（mouth.py）。返事・話しかけ・議事録・歌・タッチ・声の登録・あいさつが、ここを通る
    voice = session.userdata.mouth = mouth.Mouth(session)
    tap = speakers.AudioTap()
    # 返事ごとのトークン数（usage.py）。指示を短くしたときの比べる基準
    usage_log = usage.UsageLog()
    session.on('session_usage_updated', usage_log.on_usage)
    debug_log.attach(session, ctx.room, agent)

    def on_track(track: rtc.Track, publication, participant: rtc.RemoteParticipant) -> None:
        if track.kind == rtc.TrackKind.KIND_AUDIO and publication.source == rtc.TrackSource.SOURCE_MICROPHONE:
            tap.attach(track)   # Unity のマイク（会議では、仮想ケーブルで届く会議の声）
    ctx.room.on('track_subscribed', on_track)
    ctx.add_shutdown_callback(voice.reactions.close)
    import inference_trace
    ctx.add_shutdown_callback(inference_trace.close_clients)
    session.on('conversation_item_added', voice.reactions.on_said)

    async def send(topic: str, *messages: dict) -> None:
        # アプリへの知らせ。会話が終わって部屋が閉じたあと（議事録の清書の結果など）は送れないので、捨てる
        try:
            for msg in messages:
                await ctx.room.local_participant.publish_data(
                    json.dumps(msg, ensure_ascii=False), reliable=True, topic=topic)
        except Exception as e:
            logger.info('アプリへ送れない（%s）: %s', topic, type(e).__name__)

    def publish_reaction(msg):
        asyncio.create_task(send('ciel.event', msg))

    voice.reactions.publish = publish_reaction
    agent.events.dispatch = lambda expression, ttl: voice.reactions.expression(expression, seconds=ttl / 1000)

    def notify(msg: dict) -> None:
        if msg.get('type') == 'youtube.state' and msg.get('state') in ('off', 'error', 'connecting'):
            voice.reactions.reset('comment')
        if msg.get('type') == 'env.state' and not msg.get('linked'):
            voice.reactions.reset('game')
            voice.reactions.reset('work')
        if msg.get('type') == 'character.expression':
            voice.reactions.expression(msg['expression'], seconds=msg.get('ttl_ms', 3000) / 1000)
            return
        publish_reaction(msg)
    # いまのシエル（activity.py）：心・道具・体の、いまの動き。止まって見えるとき、どこで待っているかをアプリで見る
    act = agent.activity = activity_.Activity(notify)
    act.start()
    ctx.add_shutdown_callback(act.close)
    session.on('agent_state_changed', act.agent_state)
    session.on('function_tools_executed', act.tools_executed)
    agent.conversation_decision = ConversationDecision(observe=lambda **state: act.controller("decision", **state),
        observe_continuation=lambda **state: act.controller("continuation", **state),
        enabled=os.environ.get("CIEL_INITIATIVE", "1") == "1")
    session.on('function_tools_executed', agent.conversation_decision.feedback)
    session.on('user_state_changed', agent.conversation_decision.on_user_state)
    ctx.add_shutdown_callback(agent.conversation_decision.close)
    # エラーの係（errors.py）：道具・裏の処理・体のエラーを記録し、アプリの接続の表示に知らせる
    errors.ERRORS.notify = notify
    errors.ERRORS.install(asyncio.get_running_loop())
    # 聞き取り・返事・読み上げの失敗（残高切れなど）と、それで会話が止まったことを、アプリの接続の表示に出す（health.py）
    checkup = health.Health(notify)
    session.on('error', checkup.on_error)
    session.on('close', checkup.on_close)
    # 会話のしかた（mode.py）。いまの答え方・覚えていることの出し方は、変わるたびに Unity へ知らせる
    style = mode.ConversationStyle(agent, agent.instructions_for, can_quiet=VOICE == 'irodori')
    def publish_style(state):
        agent.conversation_decision.configure(
            os.environ.get('CIEL_INITIATIVE', '1') == '1' and style.talk != 'quiet')
        notify(state)
    style.publish = publish_style
    history = Conversation()
    session.userdata.history = history
    # 会話のまとめ（議事録など。minutes.py）。始めと終わりは、アプリのボタン・管理用のコマンド（ciel.minutes）と、声（道具 tools/minutes.py）から
    minute_taker = minutes.Minutes(book, agent.persona.minutes_instructions, history,
                                   agent.persona.minutes_live_instructions)
    session.userdata.minutes = minute_taker
    summary_seq = 0

    def publish_summary(state) -> None:
        # まとめの中身は大きいので、分けて送る（アプリが seq ごとにつなぐ）
        nonlocal summary_seq
        summary_seq += 1
        asyncio.create_task(send('ciel.summary', *minutes.packets(state, summary_seq)))
    minute_taker.on_state = publish_summary
    minute_taker.on_progress = notify
    replies = turns.TurnReplies(session, book, tap, style, agent.persona.talk_quiet_turn_instructions,
                                agent.aizuchi if AIZUCHI else None, history=history, minutes=minute_taker, nod=NOD)
    async def publish_research(packet):
        await ctx.room.local_participant.publish_data(
            json.dumps(packet, ensure_ascii=False), reliable=True, topic='ciel.research')
    researcher = WebResearcher(history, agent.persona.research_instructions, publish_research)
    session.userdata.researcher = researcher
    if PIPELINE:
        # 心：返事のたびに会話の記録から文脈を作る（mind.py）。話者は返事の前に turns.py が決める
        # 付箋の一覧：頼まれたこと・していることの今の状態を、心・小脳・アプリが同じ 1 つで見る（board.py）
        tasks = board.Board()
        tasks.on_change = notify
        minute_taker.board = tasks
        # ゲームの体（game_env.py）。アプリの設定でオンにしたときだけ受け持つ。
        # 出来事は、話の切れ目に心が知らせる（why 'game'）
        body = game
        if body is not None:
            body.say, body.diary, body.board, body.notify = voice.react_latest, ciel_diary, tasks, notify
            body.activity = act
            act.titles.update(body.titles)
        # 長い目的の係（goals.py）。ゲームの体があるときだけ。目的と段はアプリと配信の画面へ goal.state で送る（topic ciel.goal）
        goal_runner = None
        if body is not None:
            def goal_publish(m: dict) -> None:
                asyncio.create_task(send(goals.TOPIC, m))
                act.changed()   # 目的の係が体で進めている段（いま）も変わる

            def goal_say(why: str, **kw) -> None:
                if 'text' in kw:
                    return voice.say_latest(why, **kw)
                act.log(kw.get('instructions', '').strip('[]'), 'info')   # 目的の係からの知らせ（いま の最近のこと）
                voice.react_latest(why, reaction_kind='work.result', **kw)
            goal_runner = goals.GoalRunner(goal_say, publish=goal_publish, env=body)
            ctx.add_shutdown_callback(goal_runner.close)
            goal_runner.presence = lambda: style.presence
            goal_runner.owner_name = lambda: (book.owner_name or None) if book is not None else None   # 名簿の呼び名（値）
            body.goals = goal_runner   # 係が体を使っているあいだは、心の体の道具を断る

            def goal_record(event_id: str, fact: str) -> None:
                # 体が終わりの言葉を話すときも、作業が終わったことを会話の流れへ残す（心がそれをきっかけに考える）
                h = getattr(session.userdata, 'history', None)
                if h is not None:
                    h.event(source='work', event_id=event_id, occurred_at=time.time(), kind='work.result', fact=fact)
            goal_runner.record = goal_record

            def goal_ended(w: dict) -> bool:
                # 作業が終わった：シエルが次の一手を自分で決める。持ち主が止めた・決定を使えないときは、今までどおり知らせる
                decision = getattr(agent, 'game_decision', None)
                if (decision is None or not decision.supported() or not decision.autonomy_allowed
                        or not game_decision.after_work(w) or not agent.persona.work_end_instructions):
                    return False
                asyncio.create_task(voice.say_when_free('work_end', wait=60.0, settle=0.5, anyway=True))
                return True
            goal_runner.ended = goal_ended
            ctx.room.on('data_received', goal_runner.on_data)   # アプリの「止める」「続ける」（goal.control）
        session.userdata.goals = goal_runner
        if body is not None:
            ctx.room.on('data_received', body.on_data)
            ctx.add_shutdown_callback(body.close)   # 会話が終わったら切る（体はその場で待つ）
        # 目（eyes.py）：アプリから送られた画像を受け取り、話の切れ目に心が見て話す（why 'image'）
        seeing = eyes_.Eyes(voice.say_latest, agent.persona.image_caption_instructions, notify=notify)
        await seeing.prepare()
        if body is not None:
            body.eyes = seeing   # ゲームの体の目で撮った景色も、同じ目の係が受ける
        ctx.room.register_byte_stream_handler(eyes_.TOPIC, seeing.on_stream)
        agent.mind = mind.Mind(history, style=style, minutes=minute_taker,
                               quiet_turn=agent.persona.talk_quiet_turn_instructions,
                               brief_instructions=agent.persona.mind_brief_instructions, board=tasks, body=body,
                               eyes=seeing, self_image=agent.persona.self_image)
        agent.mind.goals = goal_runner
        if body is not None:
            from core_host import CoreHost
            core_host = CoreHost(agent, book)
            body.core_endpoint = await core_host.start()
            ctx.add_shutdown_callback(core_host.close)
        if body is not None:
            agent.mind.is_owner = lambda: (book is None or book.owner_id is None
                                           or (book.last is not None and book.last.person_id == book.owner_id))
            # The owner's words while a game is played: one decision of what to say and do (game_decision.py)
            agent.game_decision = game_decision.GameDecision(goal_runner, agent.persona.game_decide_instructions,
                authorized=lambda: agent.mind.is_owner() and not agent.mind.from_comment)
            session.on('user_input_transcribed', lambda ev: agent.game_decision.on_transcribed(ev, agent.mind.is_owner()))
            session.on('user_state_changed', agent.game_decision.on_user_state)
            ctx.add_shutdown_callback(agent.game_decision.close)
        if world_voice.world_url():
            # ゲーム中の博士の言葉は、段2の判断ループが話すことと世界ですることを一度に決める（world_voice.py）
            memory = await book.greeting_context(True) if book is not None else ''
            world = world_voice.WorldVoice(
                world_voice.world_url(), world_instructions(agent.persona, agent.grown, memory), voice,
                join_key=os.environ.get('CIEL_WORLD_JOIN_KEY') or None,
                reflect_note=agent.persona.world_reflect_note, play_note=agent.persona.world_play_note,
                # 振り返りで書いた、博士と話したくなる出来事は、中核の思い出へ
                on_memory=lambda text: ciel_diary.add('ゲームで遊んだ', text, memory_kind='game_event', importance=4))
            if await world.start():
                agent.game_decision = world
                session.on('user_input_transcribed', lambda ev: world.on_transcribed(ev, agent.mind.is_owner()))
                ctx.add_shutdown_callback(world.close)
        voice.before_say = agent.mind.on_say   # 議事録・歌の知らせ・声の登録の一言は心が作る
        agent.mind.waiting = voice.waiting     # 切れ目を待っている知らせは、相手への返事の中で伝える

        def on_said(ev) -> None:
            # 知らせを添えた返事を言い終えたら、その知らせはあとで言わない（途中で止められたら、知らせは待ち続ける）
            item = ev.item
            if getattr(item, 'role', None) != 'assistant' or agent.mind.handed is None:
                return
            if not getattr(item, 'interrupted', False) and (item.text_content or '').strip():
                voice.drop(agent.mind.handed)
            agent.mind.handed = None
        session.on('conversation_item_added', on_said)
        agent.replies, agent.style = replies, style
        replies.stall_watch = False   # 区切りは LiveKit が決めるので、Realtime の区切りが来ない見張りは使わない
    # 歌を聴く（singing.py）。聴いているあいだは会話モデルへ声を送らず、シエルから話しかけない
    song = singing.SongListener(session, tap, agent.persona.singing_feedback) if VOICE == 'irodori' else None
    session.userdata.song = song
    if song is not None:
        song.diary = ciel_diary
        voice.reactions.singing = lambda: song.active
        voice.reactions.emergency = song.emergency_stop
        def song_event(msg):
            if msg.get('type') == 'song.live':
                envelope = voice.reactions.envelope('song', 'song.change',
                    {k: v for k, v in msg.items() if k != 'type'}, event_id=msg['event_id'])
                envelope['occurred_at'] = msg['occurred_at']
                voice.reactions.receive('song', envelope, why='song', expression=msg.get('expression') or None)
            notify(msg)
        song.publish = song_event
        song.preamble = agent.preamble   # 「どうぞ」を 2 文までにする
    if models.LOCAL_TEST and os.environ.get('CIEL_VOICE_FAST', '1') == '1':
        import inference_activity
        session.on('user_state_changed', lambda ev: inference_activity.activity.update(user=ev.new_state == 'speaking'))
        session.on('agent_state_changed', lambda ev: inference_activity.activity.update(
            agent=ev.new_state in ('thinking', 'speaking', 'initializing')))
    if REALTIME:
        session.on('user_state_changed', replies.on_user_state)
        session.on('user_input_transcribed', replies.on_transcribed)   # 文字起こしの確定で返事を作らせる
        session.on('conversation_item_added', replies.on_item)   # 多人数で、シエルの質問への答えを待つ
    elif PIPELINE:
        session.on('user_state_changed', replies.on_user_state)   # 話者の区間・話している途中の相づち
    encoder_task = None
    if SPEAKERS:
        encoder_task = asyncio.create_task(replies.load_encoder())

    # その人について覚えておくメモを、会話の裏で書く（notes.py。覚えている人で、お話を覚えることに同意した人だけ）
    if book is not None and store and MEMORY_BACKEND == 'text':
        # 博士ひとりの中核の記憶では、メモ・関係・好みを会話の終わりの 1 回の振り返りで書く（core_reflect.py、段4）
        import core_reflect
        note_taker = core_reflect.CoreReflector(book, store, ciel_diary, history, agent.persona.core_reflect_instructions,
                                                agent.persona.self_instructions)
    else:
        note_taker = notes.NoteTaker(book, agent.persona.notes_instructions, history) if book is not None and store else None
    indexer = None
    if store is not None:
        agent.recall = recall.Recall(store, embedder)
        indexer = recall.Indexer(store, embedder, recall.KeyWriter(agent.persona.memory_keys_instructions))
        indexer.start()   # 鍵と埋め込みがまだの記憶・メモを、会話の裏で埋める
        if (PIPELINE and history is not None and agent.persona.recall_mind_instructions
                and os.environ.get('CIEL_RECALL_MIND', '1') != '0'):   # 0 で切る（測定で、ありとなしを比べる）
            # システム2：静かな間に、心が思い出しを見極める（返事の始まりを待たせない。docs/services/associative-memory-ja.md）
            agent.mind_recall = recall.MindRecall(agent.recall, agent.persona.recall_mind_instructions,
                ideas_instructions=agent.persona.recall_mind_ideas_instructions, game=lambda: (
                agent.game.context() if getattr(agent, 'game', None) is not None else None),
                doing=lambda: (session.userdata.goals.doing()
                               if getattr(session.userdata, 'goals', None) is not None else None))
            if agent.mind_recall.ideas_on:
                # 心の考えをアプリの会話グラフの窓へ見せる（mind_view.py）。ひとり以外では、アプリが文を隠す
                import mind_view
                agent.mind_recall.view = mind_view.MindView(
                    notify, presence=lambda: agent.style.presence if agent.style is not None else '')
            agent.mind_recall.start(history, agent.recall_situation)
            if agent.mind_recall.speak and agent.persona.idea_voice:
                # 段階3：高い考えを、考えが終わったら自分から話す（docs/conversation/speaking-motivation-ja.md）。
                # 元の論文は何人かの会議が前提なので、ひとり・親しい人・人前のどれでも話す（2026-11-21 利用者が決めた）
                import speak_up
                agent.speak_up = speak_up.SpeakUp(session, voice, agent.mind_recall, history, agent.persona.idea_voice,
                    allowed=lambda: agent.style is None or agent.style.talk in ('normal', 'chatty'))
                session.on('user_state_changed', agent.speak_up.on_user_state)
                agent.speak_up.view = agent.mind_recall.view
                if agent.speak_up.view is not None:
                    agent.speak_up.view.speak, agent.speak_up.view.threshold = True, agent.speak_up.threshold
                agent.speak_up.start()
    session.userdata.notes = note_taker   # 道具 remember_about_speaker が、覚えることを記録係に預ける
    # シエルがその人をどう思っているか（relationship.py）。会話の終わりに、この会話を振り返って書き直す
    relation_keeper = (relationship.RelationKeeper(book, note_taker, agent.persona.relationship_instructions, history)
                       if note_taker is not None and MEMORY_BACKEND != 'text' else None)

    def on_minutes(what: str) -> None:
        # シエルに一言告げさせ（config/prompts/minutes_voice.md）、アプリのボタンの表示を合わせる。
        # 話の途中で頼まれたとき（聞く係）もあるので、話の切れ目まで待ってから、そのとき最新の知らせだけを言う
        voice.say_latest('minutes', settle=MINUTES_SETTLE,
                         instructions=minutes.LINES[what] + '\n\n' + minute_taker.context())
        notify({'v': 1, 'type': 'minutes.state', 'recording': minute_taker.recording})
    minute_taker.on_change = on_minutes
    # 声で送り先を切り替えたら、アプリの端末に覚えさせる（次につないだときも同じ送り先にする）
    minute_taker.on_destination = lambda name: notify({'v': 1, 'type': 'minutes.destination', 'selected': name})
    minute_taker.busy = voice.busy   # 送り終えたことは、話の切れ目で伝える
    if note_taker is not None:
        book.on_notes_consent = note_taker.on_consent   # 同意したら、同意の前に話したことも含めてすぐ書く
    if book is not None:
        book.on_split = history.on_split
        book.on_merge = history.on_merge
        # アプリの参加者パネル（speakers.py の state）。名簿・最後に話した人が変わるたびに知らせる
        book.on_change = notify
        # ひとり・身近な人のときは、端末の持ち主の声を優先して当てる（speakers.py の _owner_judge）
        book.private = lambda: style.presence in ('solo', 'close')
        # 声の登録（アプリの「声を登録する」）：様子をアプリへ知らせ、その間はシエルから話しかけない。登録できたらひとこと言う
        book.on_enroll = notify
        async def enrolled(name: str) -> None:
            # 最後の文を読み終えるまで待ってから言う（読んでいる途中に話し始めて、止められたことがあった）
            await asyncio.sleep(1.0)
            await voice.say_when_free('enrolled', wait=10.0, anyway=True, tool_choice='none',
                                      instructions=agent.persona.enroll_done.replace('{name}', name))
        book.on_enrolled = lambda name: asyncio.create_task(enrolled(name))
    # 書き起こし・発言時刻・その区間の話者を共通履歴へ一度だけ記録する。
    recorder = ConversationRecorder(history, replies, note_taker)
    session.on('user_input_transcribed', recorder.on_transcribed)
    session.on('conversation_item_added', recorder.on_item)

    async def close_store() -> None:
        if models.LOCAL_TEST:
            import inference_activity
            inference_activity.activity.update(user=False, agent=False)
            inference_activity.activity.quiet_since -= 3
        usage_log.summary()
        voice.summary()
        debug_log.record('end')
        await recorder.flush()   # 話者を決めている途中の発言も渡してから
        await researcher.close()
        if song is not None:
            await song.close()   # 聴いている途中の歌声は捨てる
        async def memories() -> None:
            if note_taker is not None:
                await note_taker.flush()   # 会話の終わりに、まだメモにしていない分を書く
            if relation_keeper is not None:
                await relation_keeper.flush()   # メモを書いたあとで、関係を書き直す
            await ciel_diary.drain()   # 出来事を書き終えてから、好みが育つかを見る
            if MEMORY_BACKEND != 'text':   # 中核の記憶では、好みも振り返りで見る
                await grower.flush()
        # 議事録（とっている途中なら、そこまでで下書きを送る）とメモは別々なので、並べて待つ（片方の失敗で、もう片方を止めない）
        for result in await asyncio.gather(minute_taker.flush(), memories(), return_exceptions=True):
            if isinstance(result, BaseException):
                logger.warning('会話の後片付けに失敗 error=%s', type(result).__name__)
        if indexer is not None:
            await indexer.close()
        if agent.mind_recall is not None:
            await agent.mind_recall.close()
        if agent.speak_up is not None:
            await agent.speak_up.close()
        if store is not None:
            await store.close()
    grower = growth.Grower(store, ciel_diary, agent.persona.self_instructions, agent.persona.growth_instructions)
    ctx.add_shutdown_callback(close_store)
    logger.info('persona_sha256=%s model=%s realtime_model=%s voice=%s',
                agent.persona.fingerprint, MODEL, REALTIME_MODEL if REALTIME else 'n/a', VOICE)
    logger.info('指示 %d 字・道具 %d 個', len(agent.instructions), len(agent.tools))
    debug_log.record('settings', persona_sha256=agent.persona.fingerprint, instructions_chars=len(agent.instructions),
                     tools=[getattr(t, 'id', str(t)) for t in agent.tools])
    # アプリは、会話サーバーが部屋に入るとすぐ、会話のしかたと端末の持ち主の hello を送る。受け損ねないように、入る前に受け口を作る
    ctx.room.on('data_received', style.on_data)
    if book is not None:
        ctx.room.on('data_received', book.on_data)
    # 会話の録音・文字起こしを LiveKit Cloud に残さない（仕様書 8 章：ユーザーの音声と会話を保存しない）
    readiness = None
    if PIPELINE and not TEXT_ONLY and models.LOCAL_TEST and os.environ.get('CIEL_VOICE_FAST', '1') == '1':
        readiness = await voice_preparation.prepare(agent, replies, encoder_task)
        agent.voice_readiness = readiness
        debug_log.record('voice_ready', **{k: v for k, v in readiness.items() if k != 'type'})
        def ready_request(packet):
            if packet.topic != 'ciel.event':
                return
            try:
                request = json.loads(packet.data)
            except (ValueError, UnicodeError):
                return
            if isinstance(request, dict) and request.get('v') == 1 and request.get('type') == 'voice.ready_request':
                asyncio.create_task(send('ciel.event', agent.voice_readiness))
        ctx.room.on('data_received', ready_request)
    await session.start(room=ctx.room, agent=agent, record=False,
                        **({'room_options': agents.room_io.RoomOptions(audio_input=False)} if TEXT_ONLY else {}))
    if readiness is not None:
        await send('ciel.event', readiness)
    # アプリの「まとめをとる」で選べるテンプレート（minutes.py）
    await send('ciel.event', minute_taker.templates_event())
    # Unity で相手がシエルに触れたら、反応を話す（touch.py）。誰が触ったかは、声（話していた人）から推し量る
    toucher = touch.TouchReactions(session, book, style)
    toucher.diary = ciel_diary
    replies.touch = toucher
    # シエルが話している途中の短い声で、話を止めない（interruptions.py）
    if INTERRUPT_GATE:
        gate = interruptions.InterruptionGate(session, tap)
        if gate.install():
            replies.overlap = gate
        else:   # LiveKit の中が想定と違う。LiveKit が今までどおり話し始めた瞬間に止める
            logger.warning('中断の差し替えができなかった（今までどおり、話し始めた瞬間に止める）')
    ctx.room.on('data_received', toucher.on_data)
    ctx.room.on('participant_disconnected', lambda _: toucher.reset())
    # 議事録の始めと終わり（minutes.py。アプリのボタンと minutes_admin.py が送る）
    ctx.room.on('data_received', minute_taker.on_data)
    # 歌を聴く（singing.py。アプリの札が「歌い終わった」を送る）
    if song is not None:
        ctx.room.on('data_received', song.on_data)
    # 参加者パネル（speakers.py。受け口は session.start の前に作った）
    if book is not None:
        book.notify()
    # シエルの声の大きさ（volume.py。アプリの設定画面が知らせる）
    ctx.room.on('data_received', agent.volume.on_data)
    # YouTube の配信のコメント（youtube_chat.py）。アプリの設定で配信の URL を選ぶとつなぎ、話の切れ目に返す（口の why comment）。
    # 心の無い組み立てでは、コメントから道具を使わせない（心ではコメントから使ってよい道具だけになる。tools/ の FROM_COMMENTS）
    comments = youtube_chat.YouTubeChat(voice.react_comment, history=history, notify=notify,
                                        head=agent.persona.comment_instructions, note=agent.persona.stream_note,
                                        tool_choice=None if PIPELINE else 'none')
    ctx.room.on('data_received', comments.on_data)
    if agent.mind is not None:
        agent.mind.stream = comments   # 配信中の補足（mind._notes）
    ctx.add_shutdown_callback(comments.close)
    # 画像を見られない会話サーバー（pipeline でない）：送られたら、見られないと返す（eyes.py）
    if not PIPELINE:
        ctx.room.register_byte_stream_handler(eyes_.TOPIC, eyes_.refuse(notify))
    # ゲームの環境へつなげない会話サーバー：アプリがオンにしたら、つなげないと返す（game_env.py）
    if game is None:
        ctx.room.on('data_received', game_env.refuse(notify))
    # アプリの道具（app_env.py）。アプリが知らせた道具（カードを出す・体の動き など）を、心が呼べる道具にする（心だけが使う）
    if PIPELINE:
        app = app_env.AppEnv(lambda m: send(app_env.TOPIC, m))

        def app_tools_changed() -> None:
            tools.ENV_FROM_COMMENTS.update(app.from_comments())
            if agent.capabilities is not None:
                agent.capabilities.bind_external(app.tools, 'app')
            app_tools = [agent.service_bridge.wrap(t) for t in app.tools]
            asyncio.create_task(agent.update_tools(agent.service_tools + (list(game.tools) if game is not None else []) + app_tools))
        app.on_tools = app_tools_changed
        ctx.room.on('data_received', app.on_data)
    # 音の確かめ（soundcheck.py。アプリの「シエルの声を試しに流す」）。会話モデルを使わず、決まった一言を相づちのトラックで流す
    ctx.room.on('data_received', soundcheck.SoundCheck(agent.aizuchi if AIZUCHI else None, notify).on_data)
    # アプリが部屋に入った直後に送った知らせは、会話サーバーの受け取りの準備ができる前で、届かないことがある
    # （2026-10-24、開発用の試験で 3 回に 2 回、hello か会話のしかたが届かなかった）。準備ができたので、もう一度送ってもらう
    # つなげるゲームの一覧（game_env.py の env.list）も、送り直してもらう前に送る（アプリは、これでスイッチの名前を出す）
    await send('ciel.event', game_env.listing(game), {'v': 1, 'type': 'device.hello_request'})
    # あいさつでは道具を使わせない（まだ誰も話していないのに、話者の状態を調べて「声の登録がまだ」と話したことがあった）
    # 今の日付・時間帯（clock.py）も添える（「おはよう」「こんばんは」を合わせる）
    if not BENCHMARK:
        await voice.say('greeting', instructions=clock.now_line() + '\n\n' + await greeting(agent, book, style),
                                     tool_choice='none')
    if agent.mind is not None:
        agent.mind.start()   # 心が「今のまとめ」を書く見回り
    if AIZUCHI:
        await agent.aizuchi.prepare(ctx.room)   # あいさつのあとに、相づちの声を読み上げておく
    if BENCHMARK:
        debug_log.record('benchmark_ready')   # 初回あいさつと課題の推論を競合させない


async def greeting(agent, book, style) -> str:
    """会話の始めのあいさつの指示。アプリの hello で端末の持ち主が分かれば（ひとり・身近な人のとき）、名前を呼んであいさつする。
    hello は会話サーバーが部屋に入ってからアプリが送るので、少しだけ待つ（古いアプリは送らないので、待ちすぎない）"""
    if book is None:
        return agent.persona.greeting
    try:
        await asyncio.wait_for(book.device_known.wait(), OWNER_WAIT)
    except asyncio.TimeoutError:
        logger.info('端末の hello が %.1f 秒で届かなかった（ふつうのあいさつ）', OWNER_WAIT)
        return agent.persona.greeting
    about = await book.greeting_context(style.presence in ('solo', 'close'))
    if not about:
        return agent.persona.greeting
    return agent.persona.greeting_owner.replace('{name}', book.owner_name) + '\n\n' + about


if __name__ == '__main__':
    agents.cli.run_app(server)
