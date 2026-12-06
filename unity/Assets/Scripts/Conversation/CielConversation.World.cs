// 会話（CielConversation）のうち、判断ループの今の様子（会話サーバーの world_view.py が送る world.state v1）。
// 世界API（CIEL_WORLD_URL）で遊ぶ経路だけで届く。決めている・操作や技が動いている・振り返っている・止めた などを持つ。
// 操作の引数・話す言葉・推論の中身は届かない。valid_for_s を過ぎても次が届かなければ、状態不明として見せる。
using System;
using System.Collections.Generic;
using UnityEngine;

namespace Ciel.Conversation
{
    partial class CielConversation
    {
        [Serializable]
        public class WorldState
        {
            public int v, revision, valid_for_s, step, phase_ms;
            public string type, stream_id, world, phase, purpose, kind, action;
            [NonSerialized] public float receivedAt;
            public static readonly string[] Phases =
                { "joining", "idle", "deciding", "acting", "checking", "waiting", "writing", "reflecting", "stopped", "error", "left" };
            public bool Fresh => valid_for_s > 0 && Time.unscaledTime - receivedAt < valid_for_s;
            /// 世界に入っている（出た・入れなかった以外）
            public bool InWorld => phase != "left";
        }

        /// 判断ループの今の様子（届いていなければ null）
        public WorldState World { get; private set; }
        readonly HashSet<string> _retiredWorldStreams = new HashSet<string>();

        void OnWorldState(byte[] data)
        {
            WorldState s;
            try { s = JsonUtility.FromJson<WorldState>(System.Text.Encoding.UTF8.GetString(data)); }
            catch (Exception) { return; }
            if (s == null || s.v != 1 || s.type != "world.state" || string.IsNullOrEmpty(s.stream_id) || s.revision <= 0
                || s.valid_for_s <= 0 || Array.IndexOf(WorldState.Phases, s.phase) < 0) return;
            var before = World;
            if (_retiredWorldStreams.Contains(s.stream_id)) return;
            if (before != null)
            {
                if (before.stream_id == s.stream_id && s.revision <= before.revision) return;
                if (before.stream_id != s.stream_id) _retiredWorldStreams.Add(before.stream_id);
            }
            s.receivedAt = Time.unscaledTime;
            World = s;
            Changed?.Invoke();
        }

        void ResetWorld() { World = null; _retiredWorldStreams.Clear(); }
    }

    // 判断ループの様子の文言。操作画面の札・配信カードが同じものを使う。進捗率や完了予測は作らない。
    public sealed class CielWorldPresentation
    {
        public bool visible, busy, attention;
        public string title = "", status = "", detail = "", elapsed = "";

        public static CielWorldPresentation From(CielConversation.WorldState w)
        {
            var p = new CielWorldPresentation();
            if (w == null || !w.InWorld) return p;
            p.visible = true;
            p.title = w.purpose == "play" ? "自分で遊んでいます" : w.purpose == "owner" ? "博士の頼み" : "ゲーム";
            if (!w.Fresh)
            {
                p.status = "状態不明";
                p.detail = "判断ループの最新の様子を確認できていません";
                p.attention = true;
                return p;
            }
            var name = string.IsNullOrEmpty(w.action) ? "" : $"「{w.action}」";
            (p.status, p.detail) = w.phase switch
            {
                "joining" => ("入っています", "ゲームに入っています"),
                "idle" => ("待っています", w.purpose == "play" ? "次の遊びを選んでいます" : "博士の言葉を待っています"),
                "deciding" => ("考えています", "話すこと・することを決めています"),
                "acting" => (w.kind == "skill" ? "技を使っています" : "動いています",
                             (w.kind == "skill" ? "技" : "操作") + name + "の結果を待っています"),
                "checking" => ("確かめています", "世界の様子を確かめています"),
                "waiting" => ("様子を見ています", "決めた時間だけ待っています"),
                "writing" => ("技を書いています", "技" + name + "を読んだり直したりしています"),
                "reflecting" => ("振り返っています", "遊んだことを作業場に書いています"),
                "stopped" => ("止まりました", "博士の次の言葉を待っています"),
                "error" => ("止まっています", "判断ループが止まりました。会話はそのまま続きます"),
                _ => ("状態不明", "")
            };
            p.busy = w.phase is "deciding" or "acting" or "checking" or "waiting" or "writing" or "reflecting";
            p.attention = w.phase == "error";
            var seconds = (w.phase_ms / 1000f) + Math.Max(0f, Time.unscaledTime - w.receivedAt);
            if (p.busy) p.elapsed = $"{(int)seconds}秒";
            return p;
        }

        public string Chip => string.IsNullOrEmpty(elapsed) ? $"ゲーム：{status}" : $"ゲーム：{status} {elapsed}";
        public string Summary => string.Join("\n", Array.FindAll(new[] { title, status, detail }, s => !string.IsNullOrEmpty(s)));
    }
}
