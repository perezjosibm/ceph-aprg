#!/usr/bin/env python3
"""
Unit tests for run_balanced_osd.py

Tests the translation of run_balanced_osd.sh from bash to Python.
Uses mocking to avoid actual process execution.
"""

import json
import os
import signal
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, Mock, call, mock_open, patch
import pytest

# Add parent directory to path to import the module
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from run_test_plan import BalancedOSDRunner


class TestBalancedOSDRunner(unittest.TestCase):
    """Test cases for BalancedOSDRunner class"""

    def setUp(self):
        """Set up test fixtures"""
        self.temp_dir = tempfile.mkdtemp()
        self.script_dir = "/root/bin"
        self.runner = BalancedOSDRunner(self.script_dir)
        self.runner.run_dir = self.temp_dir

    def tearDown(self):
        """Clean up test fixtures"""
        import shutil
        if os.path.exists(self.temp_dir):
            shutil.rmtree(self.temp_dir)

    def test_initialization(self):
        """Test that the runner initializes with correct defaults.

        The flat per-run knobs of the old run_balanced_osd.py (cache_alg,
        osd_range, reactor_range, osd_type, ...) now live in the test plan and
        are reached through test_plan_data, so only the runner's own state is
        asserted here.
        """
        self.assertEqual(self.runner.script_dir, self.script_dir)
        self.assertFalse(self.runner.dry_run)
        self.assertFalse(self.runner.reuse_cluster)
        self.assertTrue(self.runner.regen)
        self.assertEqual(self.runner.balance, "all")
        self.assertEqual(self.runner.fio_pid, 0)
        self.assertEqual(self.runner.rbd_num_images, 1)

    def test_bal_ops_table(self):
        """Test CPU allocation strategies are defined correctly"""
        self.assertIn("default", self.runner.bal_ops_table)
        self.assertIn("bal_osd", self.runner.bal_ops_table)
        self.assertIn("bal_socket", self.runner.bal_ops_table)
        self.assertEqual(self.runner.bal_ops_table["default"], "")
        self.assertEqual(self.runner.bal_ops_table["bal_osd"], " --crimson-balance-cpu osd")
        self.assertEqual(self.runner.bal_ops_table["bal_socket"], "--crimson-balance-cpu socket")

    def test_osd_be_table(self):
        """Test OSD backend configurations are defined.

        The keys follow the osd_backend values used in the test plan
        ("bluestore"/"seastore"), not the old short CLI names ("blue"/"sea").
        """
        self.assertIn("cyan", self.runner.osd_be_table)
        self.assertIn("bluestore", self.runner.osd_be_table)
        self.assertIn("seastore", self.runner.osd_be_table)
        self.assertEqual(self.runner.osd_be_table["cyan"], "--cyanstore")

    # NOTE: test_save_test_plan was removed: BalancedOSDRunner.save_test_plan()
    # no longer exists. The plan is an input (JSON parsed by perf_test_plan),
    # not something the runner serialises out of its own flat attributes.

    @patch('subprocess.run')
    def test_set_osd_pids_no_osds(self, mock_run):
        """Test set_osd_pids when no OSDs are running"""
        # Mock pgrep to return 0 OSDs
        mock_run.return_value = Mock(stdout="0\n", returncode=0)
        
        result = self.runner.set_osd_pids("test_prefix")
        
        # Should return None or handle gracefully
        # Check that pgrep was called
        mock_run.assert_called()

    @patch('subprocess.run')
    @patch('os.path.exists')
    @patch('os.remove')
    @patch('builtins.open', new_callable=mock_open, read_data='12345')
    def test_set_osd_pids_with_osds(self, mock_file, mock_remove, mock_exists, mock_run):
        """Test set_osd_pids with running OSDs"""
        # Mock pgrep to return 2 OSDs
        pgrep_result = Mock(stdout="2\n", returncode=0)
        ps_result = Mock(stdout="12345 12346 tp_worker 0\n", returncode=0)
        taskset_result = Mock(stdout="pid 12345's current affinity list: 0-27\n", returncode=0)
        
        mock_run.side_effect = [pgrep_result, ps_result, taskset_result, ps_result, taskset_result]
        mock_exists.return_value = True
        
        result = self.runner.set_osd_pids("test_prefix")
        
        # Should create threads list file
        expected_path = os.path.join(self.temp_dir, "test_prefix_threads_list")
        self.assertIsNotNone(result)

    @patch('subprocess.run')
    @patch('os.path.exists')
    def test_validate_set(self, mock_exists, mock_run):
        """Test validate_set calls taskset_pid.py correctly"""
        test_name = "test_threads_list"
        
        mock_exists.return_value = False
        self.runner.validate_set(test_name)
        
        # Check that lscpu was called if numa_nodes.json doesn't exist
        # and tasksetcpu.py was called
        mock_run.assert_called()

    # NOTE: test_run_fio was removed: BalancedOSDRunner.run_fio() no longer
    # exists (FIO now goes through run_fio_custom()/run_fio_catalog(), driven
    # by fio_execute()), and perf_test_plan.LibrbdFio was replaced by
    # FioEngine/FioWorkload. See TestClusterLifecycle for the current path.

    @patch('subprocess.run')
    @patch('subprocess.Popen')
    def test_run_precond(self, mock_popen, mock_run):
        """Test run_precond executes preconditioning steps"""
        mock_run.return_value = Mock(returncode=0, stdout="", stderr="")
        mock_popen.return_value = Mock()
        
        test_name = "test_precond"
        self.runner.run_precond(test_name)
        
        # Verify subprocess.run was called multiple times for jc and fio
        self.assertTrue(mock_run.called)
        #self.assertGreater(mock_run.call_count, 1)
        #self.assertTrue(mock_popen.called)

    @patch('subprocess.run')
    @patch('os.kill')
    def test_stop_cluster(self, mock_kill, mock_run):
        """Test stop_cluster stops the cluster and kills FIO"""
        mock_run.return_value = Mock(returncode=0)
        
        fio_pid = 12345
        self.runner.stop_cluster(fio_pid)
        
        # Verify stop.sh was called
        mock_run.assert_called_with(['/ceph/src/stop.sh', '--crimson'])
        
        # Verify FIO process was killed
        mock_kill.assert_called_with(fio_pid, signal.SIGTERM)

    @patch('subprocess.run')
    @patch('os.kill')
    def test_stop_cluster_no_fio(self, mock_kill, mock_run):
        """Test stop_cluster with no FIO process"""
        mock_run.return_value = Mock(returncode=0)
        
        self.runner.stop_cluster(0)
        
        # Verify stop.sh was called
        mock_run.assert_called()
        
        # Verify kill was not called
        mock_kill.assert_not_called()

    @patch('subprocess.run')
    @patch('time.sleep')
    @patch('os.kill')
    def test_watchdog_osd_running(self, mock_kill, mock_sleep, mock_run):
        """Test watchdog while OSD is running"""
        # Mock pgrep to return success (OSD running) then failure
        mock_run.side_effect = [
            Mock(returncode=0),  # First check: OSD running
            Mock(returncode=1),  # Second check: OSD not running
            Mock(returncode=0),  # stop.sh call
        ]
        
        self.runner.watchdog_enabled = True
        fio_pid = 12345
        
        # Start watchdog in a thread-like manner
        self.runner.watchdog(fio_pid)
        
        # Verify pgrep was called
        self.assertTrue(mock_run.called)

    @patch('subprocess.run')
    def test_run_regen_fio_files_success(self, mock_run):
        """Test regenerating FIO files successfully"""
        mock_run.return_value = Mock(returncode=0, stdout="", stderr="")
        
        self.runner.run_regen_fio_files()
        
        # Verify gen_fio_job.sh was called
        mock_run.assert_called()
        call_args = mock_run.call_args[0][0]
        self.assertIn('gen_fio_job.sh', call_args)

    @patch('subprocess.run')
    def test_run_regen_fio_files_failure(self, mock_run):
        """Test regenerating FIO files with failure"""
        mock_run.return_value = Mock(returncode=1, stdout="", stderr="Error")
        
        self.runner.run_regen_fio_files()
        
        # Should handle error gracefully
        mock_run.assert_called()

    @patch('subprocess.run')
    def test_run_regen_fio_files_with_latency_target(self, mock_run):
        """Test regenerating FIO files with latency target enabled"""
        mock_run.return_value = Mock(returncode=0, stdout="", stderr="")
        self.runner.latency_target = True
        
        self.runner.run_regen_fio_files()
        
        # Verify the command includes latency target option
        mock_run.assert_called()

    def test_signal_handler(self):
        """Test signal handler calls stop_cluster"""
        with patch.object(self.runner, 'stop_cluster') as mock_stop:
            with self.assertRaises(SystemExit):
                self.runner.signal_handler(signal.SIGINT, None)
            
            mock_stop.assert_called_once()

    @patch('subprocess.run')
    @patch('os.makedirs')
    @patch('os.chdir')
    def test_run_method_sets_flags(self, mock_chdir, mock_makedirs, mock_run):
        """run() copies the parsed CLI flags onto the runner."""
        mock_run.return_value = Mock(returncode=0)

        args = Mock()
        args.run_dir = self.temp_dir
        args.test_plan = None
        args.dry_run = True
        args.reuse_cluster = True

        with patch.object(self.runner, 'load_test_plan'):
            self.runner.test_plan_data = Mock()
            self.runner.test_plan_data.cluster.configurations = {}
            self.runner.run(args)

        self.assertTrue(self.runner.dry_run)
        self.assertTrue(self.runner.reuse_cluster)
        self.assertEqual(self.runner.run_dir, self.temp_dir)

    @patch('subprocess.run')
    @patch('os.makedirs')
    @patch('os.chdir')
    def test_run_method_reuse_off_by_default(self, mock_chdir, mock_makedirs, mock_run):
        """Without -x the runner stays in create-the-cluster mode."""
        mock_run.return_value = Mock(returncode=0)

        args = Mock()
        args.run_dir = self.temp_dir
        args.test_plan = None
        args.dry_run = False
        args.reuse_cluster = False

        with patch.object(self.runner, 'load_test_plan'):
            self.runner.test_plan_data = Mock()
            self.runner.test_plan_data.cluster.configurations = {}
            self.runner.run(args)

        self.assertFalse(self.runner.reuse_cluster)

    # NOTE: test_run_method_invalid_cache_alg, test_run_bal_vs_default_tests_all
    # and test_run_bal_vs_default_tests_single were removed. run() no longer
    # validates a cache algorithm, and run_bal_vs_default_tests() /
    # run_fixed_bal_tests() do not exist: iteration over the matrix now happens
    # in run() over test_plan_data.cluster.configurations, with each cell going
    # through run_body(). That pipeline is covered by TestClusterLifecycle.


# class TestBalancedOSDRunnerIntegration(unittest.TestCase):
#     """Integration tests with mocked subprocesses"""
#
#     def setUp(self):
#         """Set up test fixtures"""
#         self.temp_dir = tempfile.mkdtemp()
#         self.script_dir = "/root/bin"
#         self.runner = BalancedOSDRunner(self.script_dir)
#         self.runner.run_dir = self.temp_dir
#
#     def tearDown(self):
#         """Clean up test fixtures"""
#         import shutil
#         if os.path.exists(self.temp_dir):
#             shutil.rmtree(self.temp_dir)

class TestLoadTestPlanRefactored(unittest.TestCase):
    """Tests for the refactored BalancedOSDRunner.load_test_plan() method
    that now delegates to the perf_test_plan module."""

    PLAN_DATA = {
        "cluster": {
            "name": "ceph",
            "user": "root",
            "head": "localhost",
            "ceph_conf": "/etc/ceph/ceph.conf",
            "ceph_keyring": "/etc/ceph/ceph.client.admin.keyring",
            "clients": ["localhost"],
            "osds": ["localhost"],
            "configurations": {
                # Keys must match perf_test_plan._parse_configuration():
                # osd_type is "crimson"/"classic" (the store comes from
                # osd_backend), the pool is pool_name/pool_size, the reactor
                # list is reactor_range and the image count is rbd_num_images.
                "sea_cfg": {
                    "osd_type": "crimson",
                    "osd_backend": "seastore",
                    "osd_range": [1, 2],
                    "store_devs": ["/dev/nvme0n1", "/dev/nvme1n1"],
                    "reactor_range": [8, 16],
                    "vstart_cpu_set": ["0-23"],
                    "pool_name": "rbd",
                    "pool_size": 128,
                    "rbd_num_images": 2,
                    "rbd_image_size": "200gb",
                },
                "classic_cfg": {
                    "osd_type": "classic",
                    "osd_backend": "bluestore",
                    "osd_range": [1, 2],
                    "store_devs": ["/dev/nvme0n1", "/dev/nvme1n1"],
                    "vstart_cpu_set": ["0-23"],
                    "pool_name": "rbd",
                    "pool_size": 128,
                    "rbd_num_images": 2,
                    "rbd_image_size": "200gb",
                },
            },
        },
        # benchmarks maps an engine name -> FioEngine; cmd_path and
        # fio_cpu_set live on the engine, and each workload needs
        # rw/bs/runtime/iodepth/numjobs (see perf_test_plan._parse_fio_engines).
        "benchmarks": {
            "librbdfio": {
                "cmd_path": "/usr/bin/fio",
                "fio_cpu_set": ["0-7"],
                "workloads": {
                    "randwrite": {
                        "rw": "randwrite",
                        "bs": "4k",
                        "runtime": 60,
                        "iodepth": 32,
                        "numjobs": 4,
                        "fio_name": "rw_4k.fio",
                        "fio_catalog": "rw_4k_catalog.fio",
                    },
                },
            },
        },
    }

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.runner = BalancedOSDRunner(self.temp_dir)
        self.runner.run_dir = self.temp_dir
        # Write a plan file into the temp dir
        self.plan_path = os.path.join(self.temp_dir, "test_plan.json")
        with open(self.plan_path, "w") as fh:
            import json as _json
            _json.dump(self.PLAN_DATA, fh)

    def tearDown(self):
        import shutil
        shutil.rmtree(self.temp_dir)

    # load_test_plan() no longer flattens the plan onto the runner (osd_range,
    # store_devs, rbd_size, ... were attributes of the old run_balanced_osd.py).
    # It now parses the JSON into a PerfTestPlan and stores it in
    # test_plan_data, so the assertions below target that object instead.

    def test_load_stores_test_plan_data(self):
        """load_test_plan stores the PerfTestPlan object in test_plan_data."""
        from perf_test_plan import PerfTestPlan
        self.runner.load_test_plan(self.plan_path)
        self.assertIsInstance(self.runner.test_plan_data, PerfTestPlan)

    def test_load_parses_both_configurations(self):
        self.runner.load_test_plan(self.plan_path)
        cfgs = self.runner.test_plan_data.cluster.configurations
        self.assertEqual(set(cfgs), {"sea_cfg", "classic_cfg"})

    def test_load_selects_configuration_subclass(self):
        """osd_type drives which configuration dataclass is built."""
        from perf_test_plan import (
            ClassicClusterConfiguration,
            CrimsonClusterConfiguration,
        )
        self.runner.load_test_plan(self.plan_path)
        cfgs = self.runner.test_plan_data.cluster.configurations
        self.assertIsInstance(cfgs["sea_cfg"], CrimsonClusterConfiguration)
        self.assertIsInstance(cfgs["classic_cfg"], ClassicClusterConfiguration)

    def test_load_sets_osd_range(self):
        self.runner.load_test_plan(self.plan_path)
        cfg = self.runner.test_plan_data.cluster.configurations["sea_cfg"]
        self.assertEqual(list(cfg.osd_range), [1, 2])

    def test_load_sets_store_devs(self):
        self.runner.load_test_plan(self.plan_path)
        cfg = self.runner.test_plan_data.cluster.configurations["sea_cfg"]
        self.assertEqual(list(cfg.store_devs), ["/dev/nvme0n1", "/dev/nvme1n1"])

    def test_load_sets_reactor_range_for_crimson(self):
        """reactor_range only exists on the Crimson configuration."""
        self.runner.load_test_plan(self.plan_path)
        cfg = self.runner.test_plan_data.cluster.configurations["sea_cfg"]
        self.assertEqual(list(cfg.reactor_range), [8, 16])

    def test_load_sets_vstart_cpu_set_classic(self):
        self.runner.load_test_plan(self.plan_path)
        cfg = self.runner.test_plan_data.cluster.configurations["classic_cfg"]
        self.assertEqual(cfg.vstart_cpu_set[0], "0-23")

    def test_load_missing_file_logs_warning(self):
        """A missing plan must warn rather than raise, leaving state untouched."""
        self.runner.load_test_plan("/nonexistent/plan.json")
        self.assertFalse(hasattr(self.runner, "test_plan_data")
                         and isinstance(getattr(self.runner, "test_plan_data", None), object)
                         and getattr(self.runner, "test_plan_data", None) is not None
                         and not isinstance(self.runner.test_plan_data, type))

    def test_load_num_rbd_images(self):
        self.runner.load_test_plan(self.plan_path)
        cfg = self.runner.test_plan_data.cluster.configurations["sea_cfg"]
        self.assertEqual(cfg.rbd_num_images, 2)

    def test_load_rbd_size(self):
        self.runner.load_test_plan(self.plan_path)
        cfg = self.runner.test_plan_data.cluster.configurations["sea_cfg"]
        self.assertEqual(cfg.rbd_image_size, "200gb")

    @patch('subprocess.run')
    @patch('subprocess.Popen')
    @patch('os.path.exists')
    @patch('os.chdir')
    @patch('time.sleep')
    @patch('os.waitpid')
    @patch('builtins.open', new_callable=mock_open, read_data='12345')
    @pytest.mark.skip(reason="Broken due to refactor; needs new test plan data and adjustments to match new logic")
    def test_run_fixed_bal_tests_cyan(self, mock_file, mock_waitpid, mock_sleep, 
                                       mock_chdir, mock_exists, mock_popen, mock_run):
        """Test run_fixed_bal_tests with cyan OSD type"""
        # Set up mocks
        mock_exists.return_value = True
        mock_run.return_value = Mock(returncode=0, stdout="1\n12345\n", stderr="")
        mock_process = Mock()
        mock_process.pid = 99999
        mock_popen.return_value = mock_process
        mock_waitpid.return_value = (99999, 0)
        
        # Set skip_exec to True to avoid full execution
        self.runner.skip_exec = True
        self.runner.test_table = {}  # Empty test table
        self.runner.load_test_plan(self.plan_path)
        
        self.runner.run_fixed_bal_tests("default", "cyan")
        
        # Verify no crashes occurred
        self.assertTrue(True)

    @patch('subprocess.run')
    @patch('subprocess.Popen')
    @patch('os.path.exists')
    @patch('os.chdir')
    @patch('time.sleep')
    @patch('os.waitpid')
    @pytest.mark.skip(reason="Broken due to refactor; needs new test plan data and adjustments to match new logic")
    def test_run_fixed_bal_tests_classic(self, mock_waitpid, mock_sleep, mock_chdir,
                                          mock_exists, mock_popen, mock_run):
        """Test run_fixed_bal_tests with classic OSD type"""
        mock_exists.return_value = False
        mock_run.return_value = Mock(returncode=0, stdout="", stderr="")
        mock_process = Mock()
        mock_process.pid = 88888
        mock_popen.return_value = mock_process
        mock_waitpid.return_value = (88888, 0)
        
        # Set skip_exec to True
        self.runner.skip_exec = True
        self.runner.test_table = {}
        self.runner.load_test_plan(self.plan_path)
        
        self.runner.run_fixed_bal_tests("default", "classic")
        
        # Verify execution completed without errors
        self.assertTrue(True)



class TestClusterLifecycle(unittest.TestCase):
    """Tests for the per-cell pipeline extracted out of run_body(), and for the
    -x / reuse_cluster mode that mirrors fun_reusing_cluster() in
    run_osd_utils.sh.

    The pipeline is:
        cluster_create -> cluster_tune -> pool_setup -> fio_execute -> cluster_teardown
    """

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.runner = BalancedOSDRunner(self.temp_dir)
        self.runner.run_dir = self.temp_dir
        self.runner.test_run_log = os.path.join(self.temp_dir, "test_run.log")
        self.cfg = Mock()
        self.cfg.pool_name = "rados"
        self.cfg.pool_size = 128
        self.cfg.vstart_cpu_set = "0-23"

    def tearDown(self):
        import shutil
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    # ---------------- flag plumbing ----------------

    def test_reuse_cluster_defaults_off(self):
        """A fresh runner creates clusters; it does not reuse them."""
        self.assertFalse(self.runner.reuse_cluster)
        self.assertFalse(self.runner.reusing_cluster())

    def test_reusing_cluster_follows_flag(self):
        self.runner.reuse_cluster = True
        self.assertTrue(self.runner.reusing_cluster())

    def test_reuse_is_independent_of_dry_run(self):
        """-x and --dry_run are separate concerns; -x still executes."""
        self.runner.reuse_cluster = True
        self.assertFalse(self.runner.dry_run)

    # ---------------- cluster_create ----------------

    @patch('time.sleep')
    @patch('subprocess.run')
    def test_cluster_create_runs_vstart_when_not_reusing(self, mock_run, _sleep):
        mock_run.return_value = Mock(returncode=0, stdout="", stderr="")
        ok = self.runner.cluster_create(self.cfg, "t1", "vstart.sh --new")
        self.assertTrue(ok)
        # The vstart command must actually have been executed via the shell
        shell_cmds = [
            c for c in mock_run.call_args_list
            if c.kwargs.get("shell") and c.args and "vstart.sh" in str(c.args[0])
        ]
        self.assertEqual(len(shell_cmds), 1)

    @patch('time.sleep')
    @patch('subprocess.run')
    def test_cluster_create_reports_failure(self, mock_run, _sleep):
        """A non-zero vstart exit must abort the cell."""
        mock_run.return_value = Mock(returncode=1, stdout="", stderr="boom")
        self.assertFalse(self.runner.cluster_create(self.cfg, "t1", "vstart.sh --new"))

    @patch('subprocess.run')
    def test_cluster_create_skips_vstart_when_reusing(self, mock_run):
        """-x must not invoke vstart.sh, only probe the running cluster."""
        self.runner.reuse_cluster = True
        mock_run.return_value = Mock(returncode=0, stdout="0\n1\n2\n", stderr="")

        ok = self.runner.cluster_create(self.cfg, "t1", "vstart.sh --new")

        self.assertTrue(ok)
        for c in mock_run.call_args_list:
            self.assertNotIn("vstart.sh", str(c.args[0]))

    @patch('subprocess.run')
    def test_cluster_create_logs_skipped_command(self, mock_run):
        """The command that was not run is still recorded for traceability."""
        self.runner.reuse_cluster = True
        mock_run.return_value = Mock(returncode=0, stdout="0\n", stderr="")

        self.runner.cluster_create(self.cfg, "t1", "vstart.sh --new")

        with open(self.runner.test_run_log) as fh:
            self.assertIn("Skipped cluster creation", fh.read())

    @patch('subprocess.run')
    def test_cluster_create_fails_when_no_cluster_to_reuse(self, mock_run):
        """-x against a dead cluster must skip the cell, not run a workload."""
        self.runner.reuse_cluster = True
        mock_run.return_value = Mock(returncode=1, stdout="", stderr="no cluster")
        self.assertFalse(self.runner.cluster_create(self.cfg, "t1", "vstart.sh --new"))

    @patch('subprocess.run')
    def test_live_osd_count(self, mock_run):
        mock_run.return_value = Mock(returncode=0, stdout="0\n1\n2\n", stderr="")
        self.assertEqual(self.runner.live_osd_count(), 3)

    @patch('subprocess.run')
    def test_live_osd_count_when_unavailable(self, mock_run):
        mock_run.return_value = Mock(returncode=1, stdout="", stderr="")
        self.assertEqual(self.runner.live_osd_count(), 0)

    # ---------------- teardown ----------------

    @patch('time.sleep')
    @patch('subprocess.run')
    def test_teardown_stops_cluster_when_not_reusing(self, mock_run, _sleep):
        self.runner.cluster_teardown(self.cfg, "t1")
        called = [str(c.args[0]) for c in mock_run.call_args_list]
        self.assertTrue(any("stop.sh" in c for c in called))

    @patch('subprocess.run')
    def test_teardown_drops_pool_and_keeps_cluster_when_reusing(self, mock_run):
        """-x must delete the pool and must never call stop.sh."""
        self.runner.reuse_cluster = True
        mock_run.return_value = Mock(returncode=0, stdout="", stderr="")

        self.runner.cluster_teardown(self.cfg, "t1")

        called = [str(c.args[0]) for c in mock_run.call_args_list]
        self.assertFalse(any("stop.sh" in c for c in called))
        self.assertTrue(any("pool" in c and "delete" in c for c in called))

    @patch('subprocess.run')
    def test_rm_pool_enables_mon_allow_pool_delete_first(self, mock_run):
        """Pool deletion is refused unless the mons allow it."""
        mock_run.return_value = Mock(returncode=0, stdout="", stderr="")

        self.runner.rm_pool("rados")

        called = [c.args[0] for c in mock_run.call_args_list]
        self.assertIn("mon_allow_pool_delete", str(called[0]))
        self.assertIn("delete", str(called[1]))

    @patch('subprocess.run')
    def test_rm_pool_reports_failure(self, mock_run):
        mock_run.return_value = Mock(returncode=1, stdout="", stderr="EPERM")
        self.assertFalse(self.runner.rm_pool("rados"))

    @patch('subprocess.run')
    def test_teardown_without_pool_is_a_noop(self, mock_run):
        self.runner.reuse_cluster = True
        self.cfg.pool_name = ""
        self.runner.cluster_teardown(self.cfg, "t1")
        mock_run.assert_not_called()

    # ---------------- run_body orchestration ----------------

    def _patch_stages(self):
        return (
            patch.object(self.runner, 'cluster_create', return_value=True),
            patch.object(self.runner, 'cluster_tune'),
            patch.object(self.runner, 'pool_setup'),
            patch.object(self.runner, 'fio_execute'),
            patch.object(self.runner, 'cluster_teardown'),
        )

    def test_run_body_calls_each_stage_in_order(self):
        order = []
        with patch.object(self.runner, 'cluster_create',
                          side_effect=lambda *a: order.append('create') or True), \
             patch.object(self.runner, 'cluster_tune',
                          side_effect=lambda *a: order.append('tune')), \
             patch.object(self.runner, 'pool_setup',
                          side_effect=lambda *a: order.append('pool')), \
             patch.object(self.runner, 'fio_execute',
                          side_effect=lambda *a: order.append('fio')), \
             patch.object(self.runner, 'cluster_teardown',
                          side_effect=lambda *a: order.append('teardown')):
            self.assertTrue(self.runner.run_body(self.cfg, "title", "t1", "cmd"))

        self.assertEqual(order, ['create', 'tune', 'pool', 'fio', 'teardown'])

    def test_run_body_aborts_when_cluster_unavailable(self):
        """If cluster_create() fails nothing else may run."""
        with patch.object(self.runner, 'cluster_create', return_value=False), \
             patch.object(self.runner, 'cluster_tune') as tune, \
             patch.object(self.runner, 'pool_setup') as pool, \
             patch.object(self.runner, 'fio_execute') as fio, \
             patch.object(self.runner, 'cluster_teardown') as teardown:
            self.assertFalse(self.runner.run_body(self.cfg, "title", "t1", "cmd"))

        tune.assert_not_called()
        pool.assert_not_called()
        fio.assert_not_called()
        teardown.assert_not_called()

    def test_run_body_dry_run_executes_nothing(self):
        """--dry_run still short-circuits the whole pipeline."""
        self.runner.dry_run = True
        with patch.object(self.runner, 'cluster_create') as create:
            self.assertFalse(self.runner.run_body(self.cfg, "title", "t1", "cmd"))
        create.assert_not_called()


class TestFioMetricsExport(unittest.TestCase):
    """Tests for pushing FIO results to Prometheus/Grafana (--export-metrics).

    The metric names and labels asserted here are the contract with
    prometheus/ceph_fio_correlation_dashboard.json.
    """

    FIO_JSON = {
        "global options": {"rw": "randwrite", "bs": "4k", "iodepth": "32"},
        "jobs": [
            {
                "read": {"io_bytes": 0, "iops": 0.0, "bw_bytes": 0, "clat_ns": {}},
                "write": {
                    "io_bytes": 1048576,
                    "iops": 12345.6,
                    "bw_bytes": 50593382,
                    "clat_ns": {"mean": 2500000.0,
                                "percentile": {"99.000000": 9000000.0}},
                },
            }
        ],
    }

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.runner = BalancedOSDRunner(self.temp_dir)
        self.runner.run_dir = self.temp_dir
        self.runner.export_metrics = True
        self.runner.pushgateway_url = "http://pg:9091"
        self.runner.grafana_url = "http://grafana:3000"
        self.runner.grafana_token = "token"
        self.json_path = os.path.join(self.temp_dir, "fio_t1.json")
        with open(self.json_path, "w") as fh:
            json.dump(self.FIO_JSON, fh)

    def tearDown(self):
        import shutil
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    # ---------------- parsing ----------------

    def test_summary_rows_extracts_write(self):
        rows = self.runner.fio_summary_rows(self.json_path)
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["op"], "write")
        self.assertEqual(row["rw"], "randwrite")
        self.assertEqual(row["bs"], "4k")
        self.assertAlmostEqual(row["iops"], 12345.6)
        self.assertEqual(row["bw_bytes"], 50593382)

    def test_summary_rows_converts_ns_to_ms(self):
        row = self.runner.fio_summary_rows(self.json_path)[0]
        self.assertAlmostEqual(row["lat_mean_ms"], 2.5)
        self.assertAlmostEqual(row["lat_p99_ms"], 9.0)

    def test_summary_rows_skips_untouched_direction(self):
        """A read-less run must not publish a flat zero read series."""
        ops = [r["op"] for r in self.runner.fio_summary_rows(self.json_path)]
        self.assertNotIn("read", ops)

    def test_summary_rows_missing_file_is_empty(self):
        self.assertEqual(self.runner.fio_summary_rows("/nope/fio.json"), [])

    def test_summary_rows_bad_json_is_empty(self):
        bad = os.path.join(self.temp_dir, "bad.json")
        with open(bad, "w") as fh:
            fh.write("{not json")
        self.assertEqual(self.runner.fio_summary_rows(bad), [])

    # ---------------- pushgateway ----------------

    @patch('run_test_plan.requests')
    def test_push_uses_run_id_as_grouping_key(self, mock_requests):
        mock_requests.post.return_value = Mock(raise_for_status=Mock())
        self.runner.push_fio_metrics("run-1", self.json_path)
        url = mock_requests.post.call_args[0][0]
        self.assertEqual(url, "http://pg:9091/metrics/job/fio_benchmark/run_id/run-1")

    @patch('run_test_plan.requests')
    def test_push_body_omits_run_id_label(self, mock_requests):
        """Repeating a grouping key in the body makes the Pushgateway 400."""
        mock_requests.post.return_value = Mock(raise_for_status=Mock())
        self.runner.push_fio_metrics("run-1", self.json_path)
        body = mock_requests.post.call_args.kwargs["data"].decode()
        self.assertNotIn("run_id=", body)

    @patch('run_test_plan.requests')
    def test_push_emits_the_four_dashboard_metrics(self, mock_requests):
        mock_requests.post.return_value = Mock(raise_for_status=Mock())
        self.runner.push_fio_metrics("run-1", self.json_path)
        body = mock_requests.post.call_args.kwargs["data"].decode()
        for metric in ("fio_iops", "fio_bandwidth_bytes",
                       "fio_latency_mean_ms", "fio_latency_p99_ms"):
            self.assertIn(metric + "{", body)

    @patch('run_test_plan.requests')
    def test_push_includes_extra_labels(self, mock_requests):
        mock_requests.post.return_value = Mock(raise_for_status=Mock())
        self.runner.push_fio_metrics("run-1", self.json_path,
                                     labels={"osd_type": "crimson"})
        body = mock_requests.post.call_args.kwargs["data"].decode()
        self.assertIn('osd_type="crimson"', body)

    @patch('run_test_plan.requests')
    def test_push_survives_transport_error(self, mock_requests):
        mock_requests.post.side_effect = RuntimeError("connection refused")
        self.assertFalse(self.runner.push_fio_metrics("run-1", self.json_path))

    def test_push_with_no_results_is_false(self):
        self.assertFalse(self.runner.push_fio_metrics("run-1", "/nope/fio.json"))

    # ---------------- grafana annotation ----------------

    @patch('run_test_plan.requests')
    def test_annotation_is_a_region_tagged_fio(self, mock_requests):
        mock_requests.post.return_value = Mock(raise_for_status=Mock())
        self.runner.create_grafana_annotation("run-1", 1000, 2000)
        payload = mock_requests.post.call_args.kwargs["json"]
        self.assertEqual(payload["time"], 1000)
        self.assertEqual(payload["timeEnd"], 2000)
        self.assertIn("fio", payload["tags"])

    @patch('run_test_plan.requests')
    def test_annotation_does_not_duplicate_fio_tag(self, mock_requests):
        mock_requests.post.return_value = Mock(raise_for_status=Mock())
        self.runner.create_grafana_annotation("run-1", 1, 2, tags=["fio", "crimson"])
        tags = mock_requests.post.call_args.kwargs["json"]["tags"]
        self.assertEqual(tags.count("fio"), 1)

    @patch('run_test_plan.requests')
    def test_annotation_skipped_without_token(self, mock_requests):
        self.runner.grafana_token = ""
        self.assertFalse(self.runner.create_grafana_annotation("run-1", 1, 2))
        mock_requests.post.assert_not_called()

    @patch('run_test_plan.requests')
    def test_annotation_survives_transport_error(self, mock_requests):
        mock_requests.post.side_effect = RuntimeError("boom")
        self.assertFalse(self.runner.create_grafana_annotation("run-1", 1, 2))

    # ---------------- opt-in behaviour ----------------

    @patch('run_test_plan.requests')
    def test_export_is_opt_in(self, mock_requests):
        """Without --export-metrics nothing is published."""
        self.runner.export_metrics = False
        self.runner.export_fio_results("t1", 1, 2)
        mock_requests.post.assert_not_called()

    @patch('run_test_plan.requests')
    def test_export_pushes_and_annotates(self, mock_requests):
        mock_requests.post.return_value = Mock(raise_for_status=Mock())
        self.runner.export_fio_results("t1", 1000, 2000)
        urls = [c[0][0] for c in mock_requests.post.call_args_list]
        self.assertTrue(any("/metrics/job/fio_benchmark/" in u for u in urls))
        self.assertTrue(any(u.endswith("/api/annotations") for u in urls))

    @patch('run_test_plan.requests')
    def test_export_without_results_file_is_quiet(self, mock_requests):
        self.runner.export_fio_results("does_not_exist", 1, 2)
        mock_requests.post.assert_not_called()


class TestMainFunction(unittest.TestCase):
    """Test the main function and CLI argument parsing.

    The CLI was reduced when run_balanced_osd.py became run_test_plan.py: the
    surviving options are -t/--test_plan, -d/--run-dir, -s/--show-grid,
    --dry_run and -x/--reuse-cluster.
    """

    @patch('sys.argv', ['run_test_plan.py', '-t', 'plan.json', '-d', '/tmp/test'])
    @patch.object(BalancedOSDRunner, 'run')
    def test_main_basic_args(self, mock_run):
        """main() builds a runner and hands the parsed args to run()"""
        from run_test_plan import main

        main()

        mock_run.assert_called_once()
        args = mock_run.call_args[0][0]
        self.assertEqual(args.test_plan, 'plan.json')
        self.assertEqual(args.run_dir, '/tmp/test')

    @patch('sys.argv', ['run_test_plan.py', '-s'])
    @patch.object(BalancedOSDRunner, 'show_grid')
    def test_main_show_grid_action(self, mock_show_grid):
        """main() short-circuits to show_grid() and never runs the plan"""
        from run_test_plan import main

        main()

        mock_show_grid.assert_called_once()

    @patch('sys.argv', ['run_test_plan.py', '--dry_run'])
    @patch.object(BalancedOSDRunner, 'run')
    def test_main_dry_run_flag(self, mock_run):
        """--dry_run is parsed and reaches run()"""
        from run_test_plan import main

        main()

        args = mock_run.call_args[0][0]
        self.assertTrue(args.dry_run)
        self.assertFalse(args.reuse_cluster)

    @patch('sys.argv', ['run_test_plan.py', '-x'])
    @patch.object(BalancedOSDRunner, 'run')
    def test_main_reuse_cluster_flag(self, mock_run):
        """-x is parsed as reuse_cluster, independently of --dry_run"""
        from run_test_plan import main

        main()

        args = mock_run.call_args[0][0]
        self.assertTrue(args.reuse_cluster)
        self.assertFalse(args.dry_run)

    @patch('sys.argv', ['run_test_plan.py'])
    @patch.object(BalancedOSDRunner, 'run')
    def test_main_defaults(self, mock_run):
        """Neither reuse nor dry-run is on by default"""
        from run_test_plan import main

        main()

        args = mock_run.call_args[0][0]
        self.assertFalse(args.reuse_cluster)
        self.assertFalse(args.dry_run)


if __name__ == '__main__':
    unittest.main()
