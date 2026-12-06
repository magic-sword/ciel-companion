// 受信した事実から表示する。待機・思考・道具の返答待ち・体の実行を区別する。
using System;

namespace Ciel.Conversation
{
    public sealed class CielAudienceCardState
    {
        public bool visible = true, attention;
        public string heading = "シエル｜待機中", title = "今は作業していません", current = "次の呼びかけ・依頼を待っています";
        public string progress = "", elapsed = "", phase = "idle", conversation = "";
        public float fraction = -1;

        static string Seconds(float value, float age) => $"{Math.Max(0, (int)(value + age))}秒経過";

        public static CielAudienceCardState From(CielConversation.GoalState goal,
            CielConversation.ActivityState activity, bool connected, bool recent, float age = 0, bool userSpeaking = false,
            CielConversation.WorldState world = null)
        {
            var result = new CielAudienceCardState();
            if (!connected)
            {
                result.phase = "disconnected";
                result.heading = "シエル｜未接続";
                result.title = "会話に接続していません";
                result.current = "操作画面で接続を確認してください";
                result.attention = true;
                return result;
            }
            if (!CielActivityPresentation.Fresh(activity, age))
            {
                result.phase = "unknown";
                result.heading = "シエル｜状態確認中";
                result.title = "会話状態の通知を確認できていません";
                result.current = "接続・アプリとサーバーの版を確認してください";
                result.attention = true;
                activity = null;
            }
            result.conversation = activity == null ? "状態未確認" : Conversation(activity, userSpeaking);
            var body = activity?.body;
            string work = body != null && body.Active ? body.title : null;
            string summary = "";
            if (body != null && body.phase != "idle" && body.phase != "running")
            {
                result.phase = body.phase;
                result.heading = body.phase == "stopping" ? "シエル｜作業の切り替え中"
                    : body.phase == "unknown" ? "シエル｜体の状態不明" : "シエル｜作業の開始・再開待ち";
                result.title = !string.IsNullOrEmpty(body.next_title) ? body.next_title
                    : !string.IsNullOrEmpty(body.title) ? body.title : "体の状態を確認しています";
                result.current = summary = body.Description;
                result.elapsed = Seconds(body.for_s, age);
                result.attention = body.reason == "stop_timeout" || body.phase == "unknown";
            }
            else if (activity?.calls?.Length > 0)
            {
                var call = activity.calls[0];
                result.phase = "calling";
                result.heading = "シエル｜道具の返答待ち";
                result.title = call.label;
                result.current = "道具を呼び出し、返答を待っています";
                summary = call.label + "の実行開始・結果待ち";
                result.progress = string.IsNullOrEmpty(work) ? "実行開始はまだ確認できていません" : "体の作業：" + work;
                result.elapsed = Seconds(call.for_s, age);
                result.attention = call.for_s + age >= 30;
                if (result.attention) result.current = "道具の返答待ちが続いています";
            }
            else if (!string.IsNullOrEmpty(work))
            {
                result.phase = "working";
                result.heading = "シエル｜作業中";
                result.title = work;
                result.current = body.Description;
                summary = "実行中：" + work;
                result.elapsed = Seconds(body.for_s, age);
            }
            else if (userSpeaking)
            {
                result.phase = "listening";
                result.heading = "シエル｜聞き取り中";
                result.title = "話を聞いています";
                result.current = "声を受け取っています";
            }
            else if (CielActivityPresentation.Judging(activity) || (activity?.mind == "thinking"
                     && !(CielActivityPresentation.Position(activity) is "cancelled" or "failed")))
            {
                result.phase = "thinking";
                bool initiative = activity.continuation?.phase == "continuing";
                result.heading = initiative ? "シエル｜続きの判断中" : "シエル｜考え中";
                result.title = initiative ? "次に話す・することを考えています"
                    : activity.thinking_origin == "tool_result" ? "道具の結果を確認しています"
                    : activity.thinking_origin == "comment" ? "コメントへの返事を考えています" : "返事・次の行動を考えています";
                result.current = activity.mind == "speaking" ? "話しながら次の判断を進めています"
                    : "話すこと・行動することを選んでいます";
                result.elapsed = activity.mind == "thinking" ? Seconds(activity.mind_for, age) : "";
                summary = result.title;
            }
            else if (activity?.mind == "speaking")
            {
                result.phase = "speaking";
                result.heading = "シエル｜発話中";
                result.title = "話しています";
                result.current = "声で返事をしています";
            }
            else if (activity?.continuation?.phase is "cancelled" or "failed")
            {
                result.phase = activity.continuation.phase;
                result.heading = result.phase == "failed" ? "シエル｜会話のエラー" : "シエル｜会話を中断";
                result.title = CielActivityPresentation.Continuation(activity);
                result.current = "次の呼びかけを受け付けます";
                result.attention = result.phase == "failed";
            }
            else if (activity?.continuation?.phase == "waiting")
            {
                result.heading = "シエル｜待機中";
                result.title = CielActivityPresentation.Waiting(activity);
                result.current = "声をかけると会話を再開します";
            }
            // 判断ループ（世界APIで遊ぶ経路）が動いているなら、ゲームでしていることを見せる。goal.state は来ない経路
            var w = CielWorldPresentation.From(world);
            if (w.visible && (w.busy || w.attention || w.status == "状態不明") && result.phase is "idle" or "thinking" or "speaking")
            {
                result.phase = w.attention || w.status == "状態不明" ? "unknown" : "working";
                result.heading = "シエル｜" + w.status;
                result.title = w.title;
                result.current = w.detail;
                result.elapsed = w.elapsed.Length > 0 ? w.elapsed + "経過" : "";
                result.attention = w.attention || w.status == "状態不明";
            }
            if (goal != null && (goal.Active || (recent && result.phase == "idle")))
            {
                var view = CielWorkPresentation.From(goal);
                result.title = view.title;
                result.phase = view.phase;
                result.heading = "シエル｜" + view.status;
                result.current = view.message;
                // 計画があれば、いまの段（選択待ちならその選択）を見せる。全体は計画グラフのウィンドウへ
                var plan = goal.Fresh ? CielPlanPresentation.NowLine(goal.task?.plan) : "";
                if (!string.IsNullOrEmpty(plan) && view.phase == "running") result.current = plan;
                if (activity?.calls?.Length > 0) result.current += "\n機能：" + activity.calls[0].label + "・応答待ち";
                result.progress = view.budget;
                result.elapsed = "";
                result.fraction = -1;
                result.attention = view.attention;
            }
            return result;
        }

        public static string Conversation(CielConversation.ActivityState a, bool userSpeaking = false)
        {
            if (userSpeaking) return "声を聞いています";
            if (a?.mind == "speaking") return CielActivityPresentation.Judging(a)
                ? "話しています ／ " + CielActivityPresentation.Continuation(a) : "話しています";
            if (a?.decision?.phase is "loading" or "calling" or "reviewing") return CielActivityPresentation.Decision(a);
            if (a?.continuation?.phase is "responding" or "continuing" or "tool_result" or "cancelled" or "failed") return CielActivityPresentation.Continuation(a);
            if (a?.mind == "thinking") return a.thinking_origin switch {
                "comment" => "コメントへの返事を考えています",
                "game" => "ゲーム内の出来事への反応を考えています",
                "touch" => "触れられたことへの反応を考えています",
                "tool_result" => "結果を確認しています",
                "initiative" => "続きの判断をしています",
                _ => "返事・次の行動を考えています"
            };
            if (a?.decision?.phase is "deciding" or "loading" or "calling" or "reviewing")
                return CielActivityPresentation.Decision(a);
            return "";
        }
    }
}
