import subprocess
from threading import Event
from unittest.mock import Mock, patch

from django.test import SimpleTestCase

from deploy.single_host import run_processes, service_commands, stop_processes


class SingleHostTests(SimpleTestCase):
    def test_service_commands_use_the_platform_port_and_separate_queues(self):
        commands = service_commands({'PORT': '12345', 'TELEGRAM_SESSION_QUEUE': 'session-test',
                                     'TELEGRAM_SESSION_TRANSFER_CONCURRENCY': '3'})
        self.assertEqual(set(commands), {'web', 'worker', 'sessionworker', 'beat'})
        self.assertIn('0.0.0.0:12345', commands['web'])
        self.assertIn('celery', commands['worker'])
        self.assertIn('session-test', commands['sessionworker'])
        self.assertIn('--hostname=worker@%h', commands['worker'])
        self.assertIn('--hostname=sessionworker@%h', commands['sessionworker'])
        self.assertEqual(commands['sessionworker'][-4:], ['-c', '3', '-l', 'info'])
        self.assertEqual(commands['beat'][-3:], ['beat', '-l', 'info'])

    def test_invalid_port_or_queue_is_rejected(self):
        for environment in ({'PORT': '0'}, {'PORT': 'invalid'}, {'TELEGRAM_SESSION_QUEUE': 'celery'},
                            {'TELEGRAM_SESSION_QUEUE': 'session,celery'},
                            {'TELEGRAM_SESSION_TRANSFER_CONCURRENCY': '0'}, {'UPLOAD_WORKER_ID': 'shared'}):
            with self.subTest(environment=environment), self.assertRaises(ValueError):
                service_commands(environment)

    @patch('deploy.single_host.stop_processes')
    @patch('deploy.single_host.subprocess.Popen')
    def test_unexpected_exit_restarts_the_whole_service_even_if_exit_is_zero(self, popen, stop):
        web, worker = Mock(), Mock()
        web.poll.return_value = None
        worker.poll.return_value = 0
        popen.side_effect = [web, worker]
        self.assertEqual(run_processes({'web': ['web'], 'worker': ['worker']}, Event(), 10), 1)
        stop.assert_called_once_with([web, worker], 10)

    @patch('deploy.single_host.stop_processes')
    @patch('deploy.single_host.subprocess.Popen')
    def test_one_shot_migration_returns_its_failure_status(self, popen, stop):
        process = Mock()
        process.poll.return_value = 2
        popen.return_value = process
        self.assertEqual(run_processes({'migrate': ['migrate']}, Event(), 10, one_shot=True), 2)
        stop.assert_called_once_with([process], 10)

    @patch('deploy.single_host.stop_processes')
    @patch('deploy.single_host.subprocess.Popen')
    def test_stopping_during_startup_terminates_children_already_started(self, popen, stop):
        stopping = Event()
        process = Mock()

        def started(*args, **kwargs):
            stopping.set()
            return process

        popen.side_effect = started
        self.assertEqual(run_processes({'web': ['web'], 'worker': ['worker']}, stopping, 10), 0)
        popen.assert_called_once()
        stop.assert_called_once_with([process], 10)

    @patch('deploy.single_host.signal.SIGKILL', 9, create=True)
    @patch('deploy.single_host.os.killpg', create=True)
    def test_shutdown_signals_leaders_and_forces_stuck_groups_after_grace(self, kill_group):
        graceful, stuck = Mock(pid=101), Mock(pid=102)
        graceful.poll.return_value = None
        stuck.poll.return_value = None
        stuck.wait.side_effect = [subprocess.TimeoutExpired('worker', 0), 0]
        stop_processes([graceful, stuck], 0)
        graceful.terminate.assert_called_once()
        stuck.terminate.assert_called_once()
        self.assertEqual([entry.args[0] for entry in kill_group.call_args_list], [101, 102])
        self.assertEqual(stuck.wait.call_count, 2)
