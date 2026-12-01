#!/usr/bin/env bash

# ! Usage: ./run_test_plan.sh [-t <osd-be-type>] [-d rundir]
# !		 
# ! Run test plans to compare Classic vs Crimson OSD byexecuting Bench_script.sh with different fio workloads and CPU core/reactor distributions.
# ! -e : test plan .sh file to source, default is balanced_osd_test_plan.sh
# ! -d : indicate the run directory cd to
# ! -t :  OSD backend type: classic, cyan, blue, sea. 
# !  Runs all the balanced vs default CPU core/reactor
# !    distribution tests for the given OSD backend type, 'all' for the three of them.
# ! -b : Run a single balanced CPU core/reactor distribution tests for all the OSD backend types
# ! -x : Reuse the cluster that is already running instead of creating one with
# !      vstart.sh. Only the pool is dropped and recreated between tests, and
# !      the cluster is left running at the end. The osd/reactor counts in the
# !      test plan are NOT applied to the reused cluster -- they still appear in
# !      the test names, so prefer a plan whose dimensions match the cluster.
# !      (This option previously meant "dry run"; it no longer echoes commands
# !      without executing them.)

# Test plan experiment to compare the effect of balanced vs unbalanced CPU core distribution for the Seastar
# reactor threads -- using a pure reactor env cyanstore -- extended for Bluestore as well
#
# get the CPU distribution for the 2 general cases: 24 physical vs 52 inc. HT

# Redirect to stdout/stderr to a log file
# exec 3>&1 4>&2
# trap 'exec 2>&4 1>&3' 0 1 2 3
# exec 1>/tmp/run_balanced_osd.log 2>&1
#############################################################################################


SCRIPT_DIR=$( cd -- "$( dirname -- "${BASH_SOURCE[0]}" )" &> /dev/null && pwd )

source ${SCRIPT_DIR}/common.sh
#source ${SCRIPT_DIR}/monitoring.sh
source ${SCRIPT_DIR}/run_osd_utils.sh
#########################################
# Main:
#
trap 'echo "$(date)== INT received, exiting... =="; fun_stop ${fio_pid}; exit 1' SIGINT SIGTERM SIGHUP

STOP_AT_FIO=false
# DEfine some FIO options, or a .json test plan instead
while getopts 'ab:c:d:e:g:t:s:r:jlpxy:z:q' option; do
  case "$option" in
    a) echo "fun_show_all_tests"
       exit
        ;;
    c) OSD_CPU=$OPTARG
        ;;
    b) BALANCE=$OPTARG
        ;;
    d) RUN_DIR=$OPTARG
        ;;
    e) if [ ! -z "${OPTARG}" ] && [ -f "${TEST_PLAN_DIR}/${OPTARG}" ]; then
        TEST_PLAN="${TEST_PLAN_DIR}/${OPTARG}"
        source $TEST_PLAN
       fi
        ;;
    r) echo "fun_run_fio $OPTARG"
       exit
        ;;
    s) echo "fun_show_grid $OPTARG"
       exit
        ;;
    t) OSD_TYPE=$OPTARG
        ;;
    j) MULTI_JOB_VOL=true
        ;;
    l) LATENCY_TARGET=true
        ;;
    p) PRECOND=true
        ;;
    g) REGEN=true
        ;;
        # Seastore options -- we might include these as part of the test plan instead?
        # ALAS: these have changed! Need to finds out the actual name from vstart.sh
    y) SEA_DEV_TYPE=$OPTARG
       if [ "$SEA_DEV_TYPE" != "RANDOM_BLOCK_SSD" ] && [ "$SEA_DEV_TYPE" != "SSD" ]; then
         echo -e "${RED}== Invalid seastore backend: ${SEA_DEV_TYPE} ==${NC}"
         exit 1
       fi
       ;;
    z) CACHE_ALG=$OPTARG
       if [ "$CACHE_ALG" != "LRU" ] && [ "$CACHE_ALG" != "2Q" ]; then
         echo -e "${RED}== Invalid cache algorithm: ${CACHE_ALG} ==${NC}"
         exit 1
       fi
       ;;
       # Reuse a cluster that is already running: skip vstart.sh and only
       # recreate the pool between tests.
    x) REUSE_CLUSTER=true
       ;;
    q) STOP_AT_FIO=true
        ;;
    :) printf "missing argument for -%s\n" "$OPTARG" >&2
       usage >&2
       exit 1
       ;;
  esac
 done

 echo -e "${GREEN}== OSD_TYPE ${OSD_TYPE} BALANCE ${BALANCE} ==${NC}"
 echo -e "${GREEN}== Loading test plan from ${TEST_PLAN} ==${NC}"
 export RUN_DIR=${RUN_DIR:-/tmp/runs/$(date +%Y%m%d_%H%M%S)}

 # Create the run directory if it does not exist
 [ ! -d "${RUN_DIR}" ] && mkdir -p ${RUN_DIR}

 #fun_save_test_plan
 cd /ceph/build/

 # if [ "$REGEN" = true ]; then
 #     fun_run_regen_fio_files
 # fi
 if [ "$OSD_TYPE" == "all" ]; then
     for OSD_TYPE in classic sea; do # cyan blue 
         fun_run_bal_vs_default_tests ${OSD_TYPE} ${BALANCE}
     done
 else
    echo -e "${GREEN}==fun_run_bal_vs_default_tests: OSD_TYPE ${OSD_TYPE} BALANCE ${BALANCE} ==${NC}"
     fun_run_bal_vs_default_tests ${OSD_TYPE} ${BALANCE}
 fi
 exit
