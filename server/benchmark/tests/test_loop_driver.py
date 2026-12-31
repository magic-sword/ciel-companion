import time
import unittest
from types import SimpleNamespace

from server.benchmark.drivers import LoopDriver
from server.benchmark.report import metrics


class Trace(list):
    def __call__(self, kind, **data):
        self.append({'kind': kind, **data})

    def execution(self):
        return self


class LoopDriverTests(unittest.TestCase):
    def test_decision_retains_only_summary_ids_visible_when_inference_started(self):
        trace = Trace()
        driver = LoopDriver('', trace)
        driver.loop = SimpleNamespace(history=[dict(role='user', content='result #1'),
                                               dict(role='assistant', content='result #2')])
        for i in (1, 2):
            driver.record('world_event', event=dict(kind='action_done', action_id=i, summary=f'result #{i}'))
        driver.record('model_request')
        driver.loop.history.append(dict(role='user', content='result #2'))
        driver.record('decision', do=dict(kind='end'))
        self.assertEqual(trace[-1], dict(kind='decision', do=dict(kind='end'), action_summaries=[1]))
        driver.record('decision', do=dict(kind='end'))
        self.assertNotIn('action_summaries', trace[-1])

    def test_visible_break_result_without_summary_does_not_export_its_text(self):
        from server.agent.world_facts import event_fact
        trace = Trace()
        driver = LoopDriver('', trace)
        event = dict(kind='action_done', action_id=4, ok=True, output='private block result')
        driver.loop = SimpleNamespace(history=[dict(role='user', content=event_fact(event, 'owner'))])
        driver.action_summaries.render = lambda e: event_fact(e, 'owner')
        driver.record('world_event', event=event)
        driver.record('model_request')
        driver.record('decision', do=dict(kind='end'))
        self.assertEqual(trace[-1], dict(kind='decision', do=dict(kind='end'), action_summaries=[4]))

    def test_the_loop_records_map_onto_the_scorer(self):
        trace = Trace()
        d = LoopDriver(world_url='http://127.0.0.1:8776', trace=trace)
        d.record('model_request', role='mind', model='local')
        d.record('say', text='集めるのです')
        d.record('world_act', command='!collectBlocks("oak_log", 8)', action_id=1)
        d.record('world_event', event={'kind': 'action_done', 'action_id': 1, 'ok': False, 'reason': 'error'})
        d.record('world_query', command='!inventory')
        d.record('world_refused', command='!newAction("x")', result={'error': 'unknown_action'})
        events = d.events()
        self.assertEqual([e['kind'] for e in events], ['model_request', 'item'])
        self.assertEqual(d.events(), [])
        rows = [{'kind': 'agent_event', 'event': e} for e in events] + list(trace)
        m = metrics(rows)
        self.assertEqual(m['llm_calls'], 1)
        self.assertEqual(m['game_calls'], 3)
        self.assertEqual(m['failed_game_calls'], 1)
        self.assertEqual(m['failed_game_tasks'], 1)
        done = [e for e in trace if e['kind'] == 'game_task_result']
        self.assertEqual(done[0]['title'], '!collectBlocks("oak_log", 8)')

    def test_cutoff_distinguishes_stream_from_unpolled_reply_without_consuming_it(self):
        trace = Trace()
        driver = LoopDriver('', trace)
        driver.loop = SimpleNamespace(history=[], last_end=None, _rest=SimpleNamespace(done=lambda: False))
        driver.record('model_request')
        driver.events()
        driver.record('model_do', seconds=1)
        driver.record('decision', do={'kind': 'end', 'outcome': 'done'})
        driver.record_cutoff()
        first = trace[-1]
        self.assertTrue(first['rest_pending'])
        self.assertIsNone(first['end_at'])
        self.assertEqual(first['pending'], [])
        driver.record('model_response', seconds=2)
        driver.record('say', text='private')
        driver.loop._rest = SimpleNamespace(done=lambda: True)
        driver.loop.last_end = (time.time(), 'done')
        driver.record_cutoff()
        last = trace[-1]
        self.assertNotIn('model_response', first['turns'][0])
        self.assertFalse(last['rest_pending'])
        self.assertEqual(last['end_at'], driver.loop.last_end[0])
        self.assertNotIn('private', str(last))
        self.assertEqual([e['kind'] for e in last['pending']], ['model_response', 'item'])
        self.assertEqual([e['t'] for e in driver.events()], [e['at'] for e in last['pending']])
        self.assertEqual(last['turns'][0]['say'], last['pending'][1]['at'])

    def test_completion_and_stop_come_from_the_loop_decisions(self):
        d = LoopDriver(world_url='http://x', trace=Trace())
        d.loop = SimpleNamespace(last_end=None, last_stop=None)
        self.assertEqual(d.goal_state, {})
        now = time.time()
        d.loop.last_end = (now, 'cannot')
        self.assertEqual(d.goal_state, {})
        self.assertFalse(d.report_complete(now))
        d.loop.last_end = (now, 'done')
        self.assertEqual(d.goal_state['task']['state'], 'succeeded')
        self.assertTrue(d.report_complete(now))
        d.loop.last_stop = (now, True)
        self.assertFalse(d.stopped())          # nobody asked to stop
        d.stop_asked = now - 1
        self.assertTrue(d.stopped())
        d.stop_asked = now + 1
        self.assertFalse(d.stopped())          # a stop from before the owner's words


if __name__ == '__main__':
    unittest.main()
