#!/usr/bin/env bash
# Utils for run_balanced_osd.hs and can be shared for other scripts

[ -z "${SCRIPT_DIR}" ] && SCRIPT_DIR=$( cd -- "$( dirname -- "${BASH_SOURCE[0]}" )" &> /dev/null && pwd )

#############################################################################################
# Default values for the test plan, can be overridden by a .json file or command line args
CACHE_ALG="LRU" # LRU or 2Q
SEA_DEV_TYPE="RANDOM_BLOCK_SSD" # RANDOM_BLOCK_SSD or SSD -- currently not used, since we are using the same devices for both seastore and bluestore, but we might want to use different devices for the two backends in the future

# Use a associative array to describe a test case, so we can recreate it faithfully
# These default values should be overridden by the test plan .json file, but we
# need to set some default values for the test plan generation and validation
#OSD_RANGE="1" #"" 2 4 8 16"
#REACTOR_RANGE="1" #"1 2 4 8 16"
#VSTART_CPU_CORES="0-0" #"0-27,56-83" # inc HT -- highest performance
#OSD_CPU=${VSTART_CPU_CORES} # Currently used for Classic only

# Might try disable HT as well: so we can have the same test running on the two cases, which means that the FIO has two cases
#VSTART_CPU_CORES="0-27" #,56-83" # osd_1_range16reactor_28fio_sea
##"0-13,56-69,28-41,84-97" # 56 reactors Latency target comparison vs Classic
##VSTART_CPU_CORES="0-27" # 56 reactors Latency target comparison vs Classic-- fails recently in Crimson
#VSTART_CPU_CORES="0-51,56-107" # inc HT

# Invariant: number of CPU cores for FIO -- will be overriden by the test_plan
#FIO_CPU_CORES="96-191" #"28-55,84-111" # inc HT
#FIO_CPU_CORES="52-55,108-111" # inc HT
#FIO_CPU_CORES="14-27,70-83,42-55,98-111" # inc HT
FIO_JOBS=${SCRIPT_DIR}/fio_workloads/
FIO_SPEC="32fio" # 32 client/jobs
OSD_TYPE=cyan
ALIEN_THREADS=8 # fixed- num alien threads per CPU core
RUN_DIR="/tmp"
NUM_CPU_SOCKETS=2 # Hardcoded since NUMA has two sockets
# The following values consider already the CPU cores reserved for FIO -- no longer used since we have the VSTART_CPU_CORES and use taskset
MAX_NUM_PHYS_CPUS_PER_SOCKET=24
MAX_NUM_HT_CPUS_PER_SOCKET=52
NUMA_NODES_OUT=/tmp/numa_nodes.json

# Globals:
# export RUNTIME=300 # moved to the test plan
LATENCY_TARGET=false 
MULTI_JOB_VOL=false
PRECOND=false
WATCHDOG=false
TEST_PLAN_DIR=${SCRIPT_DIR}/test_plans/
TEST_PLAN=${TEST_PLAN_DIR}/tp_cmp_classic_seastore.sh # default test plan if none provided
# Reuse a cluster that is already running instead of creating one with
# vstart.sh (-x). Between cells of the test matrix only the pool is recreated.
REUSE_CLUSTER=false
# Deprecated alias for REUSE_CLUSTER, still set by run_balanced_osd.sh -x.
# It no longer means "dry run"; see fun_reusing_cluster().
SKIP_EXEC=false
REGEN=false # do not regenerate the .fio jobs by default
fio_pid=0 
pid_watchdog=0 

#############################################################################################
# Associative arrays to hold the test cases
declare -A test_table
declare -A test_row
declare -A bench_row
declare -A num_cpus

# CPU allocation strategies
declare -A bal_ops_table
bal_ops_table["default"]=""
bal_ops_table["bal_osd"]=" --crimson-balance-cpu osd"
bal_ops_table["bal_socket"]="--crimson-balance-cpu socket"
declare -a order_keys=( default bal_osd bal_socket )

# CLI for the OSD backend, for Classic bluestore only
declare -A osd_be_table
osd_be_table["cyan"]="--cyanstore"
osd_be_table["blue"]="--bluestore --bluestore-devs " #${STORE_DEVS}
#osd_be_table["sea"]="--seastore --osd-args \"--seastore_max_concurrent_transactions=128 --seastore_cachepin_type=${CACHE_ALG} --seastore_main_device_type=${SEA_DEV_TYPE}\" --seastore-devs "
osd_be_table["sea"]="--seastore --osd-args \"--seastore_max_concurrent_transactions=128 --seastore_cachepin_type=${CACHE_ALG}\" --seastore-devs "
#${STORE_DEVS}
#osd_be_table["sea"]="--seastore --seastore-devs ${STORE_DEVS} --osd-args \"--seastore_max_concurrent_transactions=128 --seastore_cache_lru_size=2G\""

# Number of CPU cores for each case
num_cpus['enable_ht']=${MAX_NUM_HT_CPUS_PER_SOCKET}
num_cpus['disable_ht']=${MAX_NUM_PHYS_CPUS_PER_SOCKET}

# Default options:
BALANCE="all"

#########################################
fun_save_test_plan() {
    local tt=$( fun_get_json_from_dict  test_table )
    # Produce a .json with the test plan parameters:
    read -r -d '' json <<EOF || true
    { "VSTART_CPU_CORES": "${VSTART_CPU_CORES}",
      "OSD_CPU": "${OSD_CPU}", 
      "FIO_CPU_CORES": "${FIO_CPU_CORES}", 
      "FIO_JOBS": "${FIO_JOBS}", 
      "FIO_SPEC": "${FIO_SPEC}", 
      "OSD_TYPE": "${OSD_TYPE}", 
      "STORE_DEVS": "${STORE_DEVS}",
      "NUM_RBD_IMAGES": "${NUM_RBD_IMAGES}",
      "RBD_SIZE": "${RBD_SIZE}",
      "OSD_RANGE": "${OSD_RANGE}",
      "REACTOR_RANGE": "${REACTOR_RANGE}",
      "CACHE_ALG": "${CACHE_ALG}",
      "TEST_PLAN": "${TEST_PLAN}"
   }
EOF
      #"TEST_TABLE": "${tt}" -- broken in json
    echo -e "${GREEN}== Saving test plan to ${RUN_DIR}/test_plan.json ==${NC}"
    echo "$tt" | jq . >> ${RUN_DIR}/test_table.json
    echo "$json" | jq . > ${RUN_DIR}/test_plan.json
    rc=$? 
    if [ $rc -eq 0 ]; then
        echo -e "${GREEN}== Test plan saved to ${RUN_DIR}/test_plan.json ==${NC}"
    else
        echo -e "${RED}== Error saving test plan to ${RUN_DIR}/test_plan.json ==${NC}"
    fi
}

#############################################################################################
# Original lscpu: o05
# NUMA:
#  NUMA node(s):           2
#  NUMA node0 CPU(s):      0-27,56-83
#  NUMA node1 CPU(s):      28-55,84-111
#############################################################################################
# Obtain the CPU id mapping per thread
# Returns a _list of _threads.out files
# This is repeated in monitoring.sh, consider to call that script instead
fun_set_osd_pids() {
  local TEST_PREFIX=$1
  # Should be a better way, eg ceph query
  local NUM_OSD=$(pgrep -c osd)
  echo -e "${GREEN}== Constructing list of threads and affinity for ${TEST_PREFIX} ==${NC}"
  for (( i=0; i<$NUM_OSD; i++ )); do
    [ -f "${RUN_DIR}/osd_${i}_${TEST_PREFIX}_threads.out" ] && rm -f ${RUN_DIR}/osd_${i}_${TEST_PREFIX}_threads.out
    iosd=/ceph/build/out/osd.${i}.pid
    if [ -f "$iosd" ]; then
      echo -e "${GREEN}== osd${i} pid: " $(cat "$iosd") "==${NC}"
      osd_id["osd.${i}"]=$(cat "$iosd")
      x=${osd_id["osd.${i}"]}
      # Count number, name and affinity of the OSD threads
      ps -p $x -L -o pid,tid,comm,psr --no-headers > _threads.out
      taskset -acp $x > _tasks.out
      paste _threads.out _tasks.out >> "${RUN_DIR}/osd_${i}_${TEST_PREFIX}_threads.out"
      rm -f  _threads.out _tasks.out
      echo "osd_${i}_${TEST_PREFIX}_threads.out" >>  "${RUN_DIR}/${TEST_PREFIX}_threads_list"
    else
        echo -e "${RED}== osd.${i} not found ==${NC}"
    fi
  done
  
  # Might Need to convert to .json 
  #return "${RUN_DIR}/${TEST_PREFIX}_threads_list"
}

#############################################################################################
  # This sub should also be moved to the common.sh
fun_validate_set() {
  local TEST_NAME=$1
  # From the _threads.out files: parse them into .json (might be as part of the prev step?)
  # produce a dict which keys are the cpu uid (numeric), values is a list of threads-types
  # take longest string to define the cell width, and produce an ascii grid
  [ ! -f "${NUMA_NODES_OUT}" ] && lscpu --json > ${NUMA_NODES_OUT}
  python3 ${SCRIPT_DIR}/tasksetcpu.py -c $TEST_NAME -u ${NUMA_NODES_OUT} -d ${RUN_DIR}
}

#############################################################################################
fun_show_tests() {
  local HT_STATE=$1
  echo -e "${RED}== ${HT_STATE} ==${NC}"
  max_num_cpu=$(( ${num_cpus["${HT_STATE}"]} * ${NUM_CPU_SOCKETS} ))
  echo "total cpu for ${HT_STATE}: ${max_num_cpu}"
  sorted_keys=$(for x in  "${!test_table[@]}"; do echo $x; done | sort -n -k1)
    #for NUM_OSD in "${!test_table[@]}"; do
  for NUM_OSD in ${sorted_keys}; do
      eval "${test_table["${NUM_OSD}"]}"
      #echo ${test_row["title"]}
      #echo "num OSD $NUM_OSD: range reactors" ${test_row["${HT_STATE}"]}
      for num_reactors in ${test_row["${HT_STATE}"]}; do
        this_osd=$(( NUM_OSD * num_reactors ))
        num_cores_alien=$(( max_num_cpu - this_osd ))
        num_threads_alien=$(( num_cores_alien * ALIEN_THREADS ))
        echo "This OSD ${NUM_OSD}: reactors: ${num_reactors} -- ${this_osd}, Num cpu cores for alien threads: ${num_cores_alien}, num alien threads total: ${num_threads_alien}" 
      done
    done
}

#############################################################################################
#Scans and prints the grids, useful for manual tests
fun_show_grid() {
    local test_name=$1

    fun_validate_set "${RUN_DIR}/${test_name}_threads_list"
}

#############################################################################################
fun_wait_fio() {
    local fio_pid=$1

    # Start watchdog: modified to run as a background job (subsell) since the pid returned was the 
    # same as this running script , so it killed itself!
    echo "$(date) Starting watchdog..."
    WATCHDOG=true
    ( fun_watchdog ${fio_pid} ) &
    #${SCRIPT_DIR}/watchdog.sh -p $fio_pid &
    pid_watchdog=$!

    # Wait for FIO to finish
    echo "$(date) Waiting for FIO to complete, (watchdog pid ${pid_watchdog})..."
    wait $fio_pid
    # Stop watchdog
    echo "$(date) FIO completed, killing watchdog ${pid_watchdog}..."
    kill -9 $pid_watchdog
}

#############################################################################################
fun_zip_results_custom(){
    local test_name=$1

    pushd ${RUN_DIR} 
    cd FIO/
    # Minor processing: convert into .csv table via fio_parse_jsons.py:
    ls -rt ${test_name}*.json > ${test_name}_list && \
        #${SCRIPT_DIR}/fio_parse_jsons.py -d $(pwd) -c ${test_name}_list -v --csv -t ${test_name}
    cd .. && zip -9mrq ${test_name}.zip FIO/* *.json *.csv *_top.out *_list &&
        ${SCRIPT_DIR}/fio_zip_regen_csv.py -v ${test_name}.zip && popd
}

#############################################################################################
# Run FIO with an specifio job file -- need to trigger the OSD monitoring in
# parallel, and then stop it after FIO is done, to avoid the watchdog to kill the
# script before we can collect the results
fun_run_fio_custom(){
    local OSD_TYPE=$1
    local TEST_NAME=$2
    local run_dir=$3
    local -n dict=$4
    #local pool_name=${dict[pool_type]}

    [ ! -d "${run_dir}/FIO/" ] && mkdir -p ${run_dir}/FIO/
    # for x in $(IFS=';';echo $IN); do echo "> [$x]"; done
    for io in $(IFS=','; echo ${dict[fio_iodepth]}); do 
        for numj in $(IFS=','; echo ${dict[fio_numjobs]}); do 
            echo "== io_depth: ${io} num_jobs: ${numj}=="; 
            json_name="${run_dir}/FIO/${TEST_NAME}_${numj}job_${io}io_p0.json"
            # To be unified RBD/RADOs once we test the RBD with the nrfiles and
            # rbd_size, we might rename it to a more generic name
            if [ "${dict[pool_type]}" == "rados" ]; then
                ( pool_name=${dict[pool_type]} io_depth=$io num_jobs=$numj \
                    block_size=${dict[fio_blocksize]} \
                    taskset -ac ${dict[fio_cpu_set]} fio ${FIO_JOBS}/${dict[fio_workload]} \
                    --output=${json_name}  --output-format=json ) &
            elif [ "${dict[pool_type]}" == "rbd" ]; then
                all_rbds=$(rbd ls -p ${dict[pool_type]} | tr '\n' ';')
                ( pool_name=${dict[pool_type]} io_depth=$io num_jobs=$numj \
                    rbd_name=${all_rbds} \
                    block_size=${dict[fio_blocksize]} rbd_size=${dict[rbd_size]} rbd_num_images=${dict[rbd_num_images]} \
                    taskset -ac ${dict[fio_cpu_set]} fio ${FIO_JOBS}/${dict[fio_workload]} \
                    --output=${json_name}  --output-format=json ) &
            fi
            fio_pid=$!
            ( mon_start_monitor ${run_dir} ${OSD_TYPE} $io) &
            mon_pid=$!
            fun_wait_fio $fio_pid
            echo "$(date) Killing monitoring jobs (pid ${mon_pid})..."
            kill -9 $mon_pid
            # Filter out from json_name the " Saving output of"
            sed -i "s/^.*Saving output of.*//g" ${json_name}
        done; 
    done
}

#############################################################################################
# Regenerate the FIO jobs .fio files according to the current NUM_RBD_IMAGES and LATENCY_TARGET
fun_run_regen_fio_files(){
    local -n dict=$1
    local OPTS=""
    
    echo -e "${GREEN}== Regenerating FIO RBD job files ==${NC}"
    if [ "$LATENCY_TARGET" = true ]; then
        OPTS="${OPTS} -l "
    fi
    cmd="${SCRIPT_DIR}/gen_fio_job.sh ${OPTS} -n ${dict[rbd_num_images]} -d ${SCRIPT_DIR}/fio_workloads -p ${dict[pool_type]}"
    echo "${cmd}"
    eval "${cmd}"
    rc=$? 
     if [ $rc -eq 0 ]; then
       echo -e "${GREEN}== FIO job files generated in ${FIO_JOBS} ==${NC}"
     else
       echo -e "${RED}== Error generating FIO job files in ${FIO_JOBS} ==${NC}"
     fi
}


#############################################################################################
# Useful when the cluster was created manually:
fun_run_fio(){
  local TEST_NAME=$1
  local FIO_OPTS=$2

  if [ ! -z "${FIO_OPTS}" ]; then
	  OPTS="${FIO_OPTS}"
  else
	  if [ "$MULTI_JOB_VOL" = true ]; then
		  OPTS="-j "
	  fi
	  # Need to ensure mutual exclusion between latency target and response latency
	  if [ "$LATENCY_TARGET" = true ]; then
		  OPTS="${OPTS} -l "
	  else
		  OPTS="${OPTS} -r -a "
		  #OPTS="${OPTS} -w hockey -r -a "
	  fi
  fi
  #MULTI_VOL Debug flag in place since recent RBD hangs -- temporarily disabling in favour of prefilling via rbd bench at cephmkrbd.sh
  #RBD_NAME=fio_test_0 fio --debug=io ${FIO_JOBS}rbd_prefill.fio  2>&1 > /dev/null && rbd du fio_test_0 && \
#########################################
  # Oficial FIO command:
  # x: skip response curves stop heuristic, n:no flamegraphs
  cmd="${SCRIPT_DIR}/run_fio.sh -s ${OPTS} -c ${ALL_CPU_CORES} -f $FIO_CPU_CORES -p ${TEST_NAME} -n -d ${RUN_DIR} -t ${OSD_TYPE}"
#########################################
  # Experimental: -w for single, and -k for skipping OSD monitoring
  #cmd="${SCRIPT_DIR}/run_fio.sh -s ${OPTS} -w sr -c \"0-111\" -f $FIO_CPU_CORES -p ${TEST_NAME} -n -d ${RUN_DIR}"
  #cmd="${SCRIPT_DIR}/run_fio.sh -s ${OPTS} -a -c \"0-111\" -f $FIO_CPU_CORES -p ${TEST_NAME} -n -d ${RUN_DIR} -k"
  #cmd="${SCRIPT_DIR}/run_fio.sh -s ${OPTS} -a -c \"0-111\" -f $FIO_CPU_CORES -p ${TEST_NAME} -d ${RUN_DIR}"
#########################################
  echo "${cmd}"  | tee >> ${RUN_DIR}/${test_name}_test_run.log
  ##eval "${cmd}"
  #${cmd} | tee >> ${RUN_DIR}/${test_name}_test_run.log &
  if [ "${STOP_AT_FIO}" = true ]; then
      echo "Test: $test_name" >> "${RUN_DIR}/${test_name}_test_run.log"
      echo "Command: ${cmd}" >> "${RUN_DIR}/${test_name}_test_run.log"
      exit 0
      return
  else 
  #( ${cmd} >> ${RUN_DIR}/${test_name}_test_run.log ) &
  # Needs to run sequential:
  ${cmd} >> ${RUN_DIR}/${test_name}_test_run.log
  #fio_pid=$!
  fi
}

#############################################################################################
function fun_mkrbd_custom() {
    local test_name=$1
    local run_dir=$2
    local -n dict=$3

    #local pool_name="${RBD_POOL_NAME:-crimsonpool}"
    local pool_name=${dict[pool_type]}
    ceph osd pool create ${pool_name} ${dict[pool_size]} && ceph status;
    ceph osd pool application enable ${pool_name} rbd
    #RBD_POOL_REPLICA=1
    RBD_POOL_REPLICA=${dict[replica_num]:-1}
    ceph osd pool set ${pool_name} size ${RBD_POOL_REPLICA} --yes-i-really-mean-it
    rbd_size=${dict[rbd_size]^^} # convert to uppercase, since rbd bench needs it in that format
    #NUM_RBD_IMAGES=32 # as it appears for nrfiles in the .fio files, but we can increase it if needed
    #num_volumes=$(( dict[rbd_num_images] * dict[fio_numjobs] ))
    num_volumes=$(( dict[rbd_num_images] ))
    n=$(( dict[rbd_num_images] ))
    m=$(( dict[fio_numjobs] ))
    echo "$(date) Creating ${num_volumes} volumes...(${n} images, ${m} numjobs) "
    for (( i=0; i<n ; i++ )); do
        # Should match the rbdname format in the .fio files 
        # rbdname=$clientuid.li brbd_test.$jobnum.$filenum
        # TODO: consider to use the same naming format for all the tests, 
        # make it configurable via the test plan, so we can reuse the same .fio
        # files for different test cases (eg with different number of volumes)
        #for (( j=0; j<m; j++ )); do
            rbdname="${pool_name}.${i}"
            rbd create --size ${rbd_size} ${pool_name}/${rbdname}
            rbd du ${rbdname}
            # Prefill, so we workaround the FIO prefill 
            echo "Prefilling rbd/${rbdname} with ${rbd_size} of data"
             rbd bench -p ${pool_name} --image ${rbdname} --io-size 64K --io-threads 10 \
                 --io-total ${rbd_size} --io-pattern seq --io-type write  && rbd du ${rbdname}
        #done
    done
    ceph status
    ceph osd pool ls;
    rados df; 
    #ceph osd pool set noautoscale
    #show a pool’s utilization statistics:
    rados df
    # Raw utilisation
    ceph df detail --format=json > ${run_dir}/${test_name}_ceph_df_detail.json
    # Turn off auto scaler for existing and new pools - stops PGs being split/merged
    ceph osd pool set noautoscale
    # Turn off balancer to avoid moving PGs
    ceph balancer off
    # Turn off deep scrub
    ceph osd set nodeep-scrub
    # Turn off scrub
    ceph osd set noscrub
    # Turn off RBD coalescing
    ceph config set client rbd_io_scheduler none 
}

#############################################################################################
# Cluster lifecycle helpers used by fun_run_fixed_bal_tests().
#
# NOTE on -x: it used to mean "dry run" (echo the commands, execute nothing).
# It now means "reuse the cluster that is already running": vstart.sh is
# skipped and only the pool is recreated between cells of the test matrix.
#############################################################################################

# True when the caller asked to reuse an already-running cluster (-x).
# SKIP_EXEC is honoured as a deprecated alias so that run_balanced_osd.sh -x
# keeps working; both now mean "reuse", not "dry run".
fun_reusing_cluster() {
    [[ "${REUSE_CLUSTER}" == true || "${SKIP_EXEC}" == true ]]
}

#########################################
# Compose the vstart.sh command line, test name and title for one cell of the
# test matrix. Sets the globals VSTART_CMD, TEST_NAME and TEST_TITLE, since
# bash cannot return several values.
# Args: OSD_TYPE NUM_OSD NUM_REACTORS BAL_KEY
fun_build_cluster_cmd() {
    local OSD_TYPE=$1
    local NUM_OSD=$2
    local NUM_REACTORS=$3
    local BAL_KEY=$4
    local NUM_ALIEN_THREADS=7 # default

    if [ "$OSD_TYPE" == "classic" ]; then
        TEST_TITLE="(${OSD_TYPE}) $NUM_OSD OSD classic, fixed ${FIO_SPEC}"
        VSTART_CMD="MDS=0 MON=1 OSD=${NUM_OSD} MGR=1  taskset -ac '${test_row[vstart_cpu_set]}' /ceph/src/vstart.sh\
            --new -x --localhost --without-dashboard --redirect-output ${osd_be_table[blue]} ${test_row[store_devs]}\
            --no-restart"
        TEST_NAME="${OSD_TYPE}_${NUM_OSD}osd_${FIO_SPEC}_${SUFFIX}"
    else
        TEST_TITLE="(${OSD_TYPE}) $NUM_OSD OSD crimson, $NUM_REACTORS reactor,  fixed ${FIO_SPEC}"
        # Default does not respect the balance test_row[vstart_cpu_set], but balanced does
        # # Disabling taskset for Crimson
        # TODO: will need FCM options here eventually
        VSTART_CMD="MDS=0 MON=1 OSD=${NUM_OSD} MGR=1 /ceph/src/vstart.sh\
            --new -x --localhost --without-dashboard --redirect-output ${osd_be_table[${OSD_TYPE}]} ${test_row[store_devs]}\
            --crimson ${bal_ops_table[${BAL_KEY}]} --crimson-smp ${NUM_REACTORS}\
            -o 'crimson_prometheus_port_base = 9400' -o 'crimson_prometheus_address = 0.0.0.0' --no-restart"

        TEST_NAME="${OSD_TYPE}_${NUM_OSD}osd_${NUM_REACTORS}reactor_${FIO_SPEC}_${BAL_KEY}_${SUFFIX}"

        if [ "$OSD_TYPE" == "blue" ]; then
            NUM_ALIEN_THREADS=$(( 4 * NUM_OSD * NUM_REACTORS ))
            TEST_TITLE="${TEST_TITLE} alien_num_threads=${NUM_ALIEN_THREADS}"
            VSTART_CMD="${VSTART_CMD}  --crimson-alien-num-threads $NUM_ALIEN_THREADS"
            TEST_NAME="${OSD_TYPE}_${NUM_OSD}osd_${NUM_REACTORS}reactor_${NUM_ALIEN_THREADS}at_${FIO_SPEC}_${BAL_KEY}_${SUFFIX}"
        fi
    fi
}

#########################################
# Bring up the cluster for one matrix cell, or validate the reused one.
# Args: OSD_TYPE test_name
# Returns non-zero when the cluster is not usable, so the caller skips the cell.
fun_cluster_create() {
    local OSD_TYPE=$1
    local test_name=$2
    local log="${RUN_DIR}/${test_name}_test_run.log"
    local live_osds=0

    if fun_reusing_cluster; then
        echo -e "${GREEN}== Reusing the running cluster (-x): skipping vstart.sh ==${NC}" | tee -a "${log}"
        echo "Skipped cluster creation: ${VSTART_CMD}" >> "${log}"
        [ -f /ceph/build/vstart_environment.sh ] && source /ceph/build/vstart_environment.sh
        if ! ceph status >/dev/null 2>&1; then
            echo -e "${RED}== No running cluster found: start one first, or drop -x ==${NC}" | tee -a "${log}"
            return 1
        fi
        # The matrix dimensions belong to the test plan; we cannot impose them
        # on a cluster we did not create. Say so, because the test name still
        # encodes them and would otherwise be misleading.
        live_osds=$(ceph osd ls 2>/dev/null | wc -l)
        echo -e "${GREEN}== NOTE: test plan asks for ${NUM_OSD} OSD / ${NUM_REACTORS} reactor(s); the reused cluster has ${live_osds} OSD(s) and is NOT reconfigured ==${NC}" | tee -a "${log}"
        return 0
    fi

    # Run the command to start the cluster, and redirect the output to a log file
    eval "${VSTART_CMD}" >> "${log}"

    if [ "$OSD_TYPE" == "classic" ]; then
        # Manually set the OSD process affinity:
        for x in $(pgrep osd); do
            eval "taskset -a -c -p ${test_row[vstart_cpu_set]} $x" >> "${log}"
        done
    fi

    echo "$(date) Sleeping for 10 secs..."
    sleep 10 # wait until all OSD online, pgrep?
    [ -f /ceph/build/vstart_environment.sh ] && source /ceph/build/vstart_environment.sh
    return 0
}

#########################################
# Cluster-wide settings that must hold for every run, whether the cluster was
# just created or is being reused.
fun_cluster_tune() {
    ## Disabling grid temporarly
    ##fun_show_grid $test_name
    #mon_dump_osd_threads ${test_name}
    ${SCRIPT_DIR}/cephlogoff.sh 2>&1 > /dev/null
    echo "ceph osd pool set noautoscale"
    ceph osd pool set noautoscale
    # Turn off balancer to avoid moving PGs
    ceph balancer off
    # Turn off deep scrub
    ceph osd set nodeep-scrub
    # Turn off scrub
    ceph osd set noscrub
}

#########################################
# Create the pool and, for RBD, the images the workload needs.
# Args: test_name
# TODO: make it agnostic of pool details, so can run for RADOS as well as RBD
fun_pool_setup() {
    local test_name=$1
    local log="${RUN_DIR}/${test_name}_test_run.log"
    local rbd_size=""

    case "${test_row[pool_type]}" in
        rados)
            echo "$(date) RADOS..."
            # Simply create a pool for RADOS
            echo "ceph osd pool create ${test_row['pool_type']} ${test_row['pool_size']} && ceph status;"
            ceph osd pool create ${test_row['pool_type']} ${test_row['pool_size']}
            ceph osd pool set ${test_row['pool_type']} size 1 --yes-i-really-mean-it && ceph status;
            ceph osd pool ls;
            rados df;
            ;;
        rbd)
            echo "$(date) RBD..."
            if [ "${test_row['fio_type']}" == "custom" ]; then
                fun_mkrbd_custom "$test_name" ${RUN_DIR} test_row
            else
                fun_run_regen_fio_files test_row
                rbd_size=${test_row[rbd_size]^^} # convert to uppercase, since rbd bench needs it in that format
                ${SCRIPT_DIR}/cephmkrbd.sh -n ${test_row[rbd_num_images]} -s $rbd_size \
                    -p ${test_row[pool_type]} -z ${test_row[pool_size]} 2>&1  >> "${log}"
            fi
            ;;
        *)
            echo "$(date) Other pool_type ${test_row[pool_type]} legacy..."
            #&& \${SCRIPT_DIR}/cpu-map.sh  -n osd -g "alien:4-31"
            ;;
    esac
}

#########################################
# Run the configured FIO workload for one matrix cell.
# Args: OSD_TYPE test_name
fun_fio_execute() {
    local OSD_TYPE=$1
    local test_name=$2
    local rw=""
    local io=""

    case "${test_row[fio_type]}" in
        "custom")
            echo "$(date) Starting FIO... ${test_row[fio_type]} "
            # Start monitoring OSD performance in the background
            # ${SCRIPT_DIR}/monitoring.sh -d ${RUN_DIR} -p $test_name &
            fun_run_fio_custom $OSD_TYPE "$test_name" ${RUN_DIR} test_row
            fun_zip_results_custom "$test_name"
            ;;
        "catalog") #predefined .fio files
            fun_run_fio "$test_name" "${test_row[fio_workload]}"
            echo "$(date) FIO ${fio_pid} completed: $test_name ${test_row[fio_workload]}"
            # Enable when FIO be invoked via fio_utils.sh instead of via run_fio.sh
            #fun_wait_fio $fio_pid
            ;;
        "fio_bench")
            for rw in $(IFS=','; echo ${test_row[fio_workload]}); do
                # Invoke the fio_bench.sh over the range of iodepth
                for io in $(IFS=','; echo ${test_row[fio_iodepth]}); do
                    RW=${rw} IODEPTH=${io} LOGDIR=${RUN_DIR}/${test_name} JOBDIR=${RUN_DIR}/${test_name} RUNTIME=300 RAMP_TIME=30 OSD_TYPE=seastore REPLICA_NUM=${test_row[replica_num]} ${SCRIPT_DIR}/fio_bench.sh
                    echo "$(date) FIO ${io} completed: $test_name ${rw}"
                done # iodepth
                # archive the results for this rw test
                zip -9mrq ${RUN_DIR}/${test_name}_${rw}.zip ${RUN_DIR}/${test_name}/
            done # rw
            ;;
    esac
}

#########################################
# Tear down after one matrix cell.
# When reusing a cluster (-x) we must not stop it: drop the pool instead so the
# next cell starts from a clean one.
# Args: OSD_TYPE test_name
fun_cluster_teardown() {
    local OSD_TYPE=$1
    local test_name=$2
    local log="${RUN_DIR}/${test_name}_test_run.log"
    local pool_name="${test_row[pool_type]}"

    if fun_reusing_cluster; then
        if [ -z "${pool_name}" ]; then
            echo -e "${GREEN}== Reusing cluster: no pool_type set, nothing to drop ==${NC}" | tee -a "${log}"
            return 0
        fi
        echo -e "${GREEN}== Reusing cluster: dropping pool ${pool_name} instead of stopping ==${NC}" | tee -a "${log}"
        # Pool deletion is refused unless the monitors allow it.
        ceph config set mon mon_allow_pool_delete true >> "${log}" 2>&1
        ceph osd pool delete "${pool_name}" "${pool_name}" --yes-i-really-really-mean-it >> "${log}" 2>&1 || \
            echo -e "${RED}== Could not delete pool ${pool_name}; the next run may reuse it ==${NC}" | tee -a "${log}"
        return 0
    fi

    # Should be a neater way to stop the cluster
    pushd /ceph/build
    if [ "$OSD_TYPE" == "classic" ]; then
        /ceph/src/stop.sh
    else
        /ceph/src/stop.sh --crimson
    fi
    popd
    sleep 60
}

#########################################
# Run balanced vs default CPU core/reactor distribution in Crimson using either Cyan, Seastore or  Bluestore
# Cluster creation iterating over the number of OSDs and reactors
fun_run_fixed_bal_tests() {
    local BAL_KEY=$1
    local OSD_TYPE=$2
    local NUM_ALIEN_THREADS=7 # default 
    local title=""
    #local pool_name="" #${RBD_POOL_NAME:-crimsonpool}"

    echo -e "${GREEN}== OSD type: ${OSD_TYPE} ==${NC}"

    SUFFIX="rc"
    # Set the suffix for the test name: lt for latency target, rc for response curves
    if [ "$LATENCY_TARGET" = true ]; then
        SUFFIX="lt"
    fi

    # TODO: consider refactor to a single loop: list all the combinations of NUM_OSD and NUM_REACTORS, which does
    # not apply to classic OSD
    sorted_keys=$(for x in  "${!test_table[@]}"; do echo $x; done | sort -n -k1)

    for TEST_RUN in ${sorted_keys}; do
        eval "${test_table["${TEST_RUN}"]}"
        for x in "${!test_row[@]}"; do printf "[%s]=%s\n" "$x" "${test_row[$x]}" ; done

        for NUM_OSD in $(IFS=','; echo ${test_row[osd]}); do
            # Invoke the preconditioning:
            if [ "$PRECOND" = true ]; then
                fun_run_precond "${OSD_TYPE}_${NUM_OSD}osd_${SUFFIX}"  "${test_row[store_devs]}" && \ 
                    echo -e "${GREEN}== Preconditioning completed for ${OSD_TYPE} ${NUM_OSD} OSDs ==${NC}" || \
                    echo -e "${RED}== Preconditioning failed for ${OSD_TYPE} ${NUM_OSD} OSDs ==${NC}"
            fi

            if [ "${test_row['fio_type']}" == "custom" ]; then
                FIO_SPEC="${test_row['fio_type']}"
            fi
            #for NUM_OSD in ${OSD_RANGE}; do
            #  for NUM_REACTORS in ${REACTOR_RANGE}; do
            #{dict[fio_iodepth]}); 
            for NUM_REACTORS in $(IFS=','; echo ${test_row[reactor_range]}); do

                fun_build_cluster_cmd "${OSD_TYPE}" "${NUM_OSD}" "${NUM_REACTORS}" "${BAL_KEY}"
                title="${TEST_TITLE}"
                test_name="${TEST_NAME}"

                echo -e "${GREEN}== Title: ${title}==${NC}"
                echo "Test name: $test_name"
                # For later: try number of alien cores = 4 * number of backend CPU cores (= crimson-smp)
                echo "${VSTART_CMD}"  | tee -a "${RUN_DIR}/${test_name}_test_run.log"

                ## Cluster creation (skipped, and only validated, when -x is given)
                if ! fun_cluster_create "${OSD_TYPE}" "${test_name}"; then
                    continue
                fi
                ## Cluster-wide settings
                fun_cluster_tune
                ## Pool / RBD image setup
                fun_pool_setup "${test_name}"
                ## Workload
                fun_fio_execute "${OSD_TYPE}" "${test_name}"
                ## Teardown: stop the cluster, or just drop the pool when reusing
                fun_cluster_teardown "${OSD_TYPE}" "${test_name}"
            done # reactors
        done # NUM_OSD
        # rotate log files if they exist
        #[ -f ${RUN_DIR}/${test_name}_test_run.log ] && mv ${RUN_DIR}/${test_name}_test_run.log ${RUN_DIR}/${test_name}_test_run.log.1
        gzip -9fq ${RUN_DIR}/${test_name}_test_run.log
    done # TEST_RUN
}

#########################################
# Run balanced vs default CPU core/reactor distribution in Crimson using either Cyan, Seastore or  Bluestore
# Iterate over all the balanced CPU allocation strategies, given the OSD osd-be-type
fun_run_bal_vs_default_tests() {
  local OSD_TYPE=$1
  local BAL=$2

  echo -e "${GREEN}== Balanced: ${BAL} ==${NC}"
  if [ "$BAL" == "all" ]; then
    #for KEY in "${!bal_ops_table[@]}"; do
    for KEY in "${!bal_ops_table[@]}"; do
      fun_run_fixed_bal_tests ${KEY} ${OSD_TYPE}
    done
  else
    fun_run_fixed_bal_tests ${BAL} ${OSD_TYPE}
  fi
}
#############################################################################################
# Remember to regenerate the radwrite64k.fio for the config of drives
fun_run_precond(){
    local TEST_NAME=$1
    local STORE_DEVS=$2

    echo -e "${GREEN}== Preconditioning ==${NC}"
    jc --pretty /proc/diskstats > ${RUN_DIR}/${TEST_NAME}_precond.json
    #fun_get_diskstats ${TEST_NAME}
    # 1. Secure Erase (Warning: Destroys all data): split STORE_DEVS by comma and run for each of them, since nvme format does not support multiple namespaces
    #nvme format /dev/nvme0n1 -s 1
    for dev in $(IFS=','; echo ${STORE_DEVS}); do 
        echo -e "${GREEN}== Secure Erase $dev ==${NC}"
        nvme format $dev -s 1 --force
        #nvme format $dev -s 1 --force --lbaf=1 # not supported by NVME drives in o05
    done

    # 2. Sequential Precondition (2 passes): 
    for dev in $(IFS=','; echo ${STORE_DEVS}); do 
        fio --name=precond_seq --filename=$dev --ioengine=libaio --direct=1 \
            --rw=write --bs=1M --loops=2 --numjobs=1  --size=100% &
    done
    wait # wait for all preconditioning jobs to finish

    # 3. Random Precondition (The "Steady State" soak)
    echo -e "${GREEN}== Preconditioning one hour soak $(date) ==${NC}"
    for dev in $(IFS=','; echo ${STORE_DEVS}); do 
        fio --name=precond_rand --filename=$dev --ioengine=libaio --direct=1 \
            --rw=randwrite --bs=4k --runtime=3600 --time_based --numjobs=4 --iodepth=32 &
    done
    wait # wait for all preconditioning jobs to finish
    #fio ${FIO_JOBS}randwrite64k.fio --output=${RUN_DIR}/precond_${TEST_NAME}.json --output-format=json
    if [ $? -ne 0 ]; then
        echo -e "${RED}== FIO preconditioning failed ==${NC}"
        return 1
    fi
    #fun_get_diskstats ${TEST_NAME}
    # We might need to exted to get a non-destructive option since we might need to look at further measurements
    jc --pretty /proc/diskstats | python3 ${SCRIPT_DIR}/diskstat_diff.py -d ${RUN_DIR} -a  ${TEST_NAME}_precond.json 
    return 0
}

#############################################################################################
# Stop the cluster and kill the FIO process 
fun_stop() {
    local pid_fio=$1

    echo "$(date)== Stopping the cluster... =="
    /ceph/src/stop.sh --crimson
    if [[ $pid_fio -ne 0 ]]; then
         echo "$(date)== Killing FIO with pid $pid_fio... =="
         kill -15 $pid_fio # TERM
         #pkill -15 -P $pid_fio # descendants
    fi
    # Kill all the background jobs
    jobs -p | xargs -r kill -9
    # remaining process in the group
    #kill 0
}

#############################################################################################
# Watchdog to monitor the OSD process, if it dies, kill FIO and exit
fun_watchdog() {
    local pid_fio=$1
    
    while pgrep osd >/dev/null 2>&1 && [[ "$WATCHDOG" == "true" ]]; do
        sleep 1
    done
    # If we reach here, it means the OSD process is not running
    # We can stop the FIO process and exit
    if [[ "$WATCHDOG" == "true" ]]; then
        WATCHDOG=false
        echo "$(date)== OSD process not running, quitting ... =="
        fun_stop $pid_fio
    fi 
}

