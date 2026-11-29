#!/bin/bash
# file: runScript.sh
#
# This script will run automatically after startup, and make next schedule
# according to the "schedule.wpi" script file
#

# delay if first argument exists
if [ ! -z "$1" ]; then
  sleep $1
fi

# get current directory and schedule file path
cur_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
schedule_file="$cur_dir/schedule.wpi"

# utilities
. "$cur_dir/utilities.sh"
legacy_alarm_owner || exit 1

# pending until system time gets initialized
while [[ "$(date +%Y)" == *"1969"* ]] || [[ "$(date +%Y)" == *"1970"* ]]; do
  sleep 1
done

# get current timestamp
cur_time=$(current_timestamp) || exit 1
echo "--------------- $(date -d @$cur_time +'%Y-%m-%d %H:%M:%S') ---------------"

extract_timestamp()
{
  IFS=' ' read -r point date timestr <<< $1
  local date_reg='(20[1-9][0-9])-([0-9][0-9])-([0-3][0-9])'
  local time_reg='([0-2][0-9]):([0-5][0-9]):([0-5][0-9])'
  if [[ $date =~ $date_reg ]] && [[ $timestr =~ $time_reg ]] ; then
    echo $(date -d "$date $timestr" +%s)
  else
    echo 0
  fi
}

extract_duration()
{
  local duration=0
  local day_reg='D([0-9]+)'
  local hour_reg='H([0-9]+)'
  local min_reg='M([0-9]+)'
  local sec_reg='S([0-9]+)'
  IFS=' ' read -a parts <<< $*
  for part in "${parts[@]}"
  do
    if [[ $part =~ $day_reg ]] ; then
      duration=$((duration+${BASH_REMATCH[1]}*86400))
    elif [[ $part =~ $hour_reg ]] ; then
      duration=$((duration+${BASH_REMATCH[1]}*3600))
    elif [[ $part =~ $min_reg ]] ; then
      duration=$((duration+${BASH_REMATCH[1]}*60))
    elif [[ $part =~ $sec_reg ]] ; then
      duration=$((duration+${BASH_REMATCH[1]}))
    fi
  done
  echo $duration
}

# The MCU stores day/hour/minute/second, not month/year. Check the first
# possible occurrence before discarding the requested full calendar date.
require_first_alarm_occurrence()
{
  local target=$1 now day clock month candidate occurrence offset
  now=$(current_timestamp) || return 1
  day=$(date -d "@$target" +%d) || return 1
  clock=$(date -d "@$target" +%H:%M:%S) || return 1
  month=$(date -d "@$now" +%Y-%m-01) || return 1
  for ((offset=0; offset<12; ++offset)); do
    candidate=$(date -d "$month +$offset month" +%Y-%m) || return 1
    occurrence=$(date -d "$candidate-$day $clock" +%s 2>/dev/null) || continue
    if (( occurrence >= now )); then
      if (( occurrence == target )); then return 0; fi
      log 'Schedule date cannot be represented by the first day-only MCU alarm occurrence.'
      return 1
    fi
  done
  return 1
}

setup_off_state()
{
  local res=$(check_sys_and_rtc_time)
  if [ ! -z "$res" ]; then
    log "$res"
    return 1
  fi 
  require_first_alarm_occurrence "$1" || return 1
  log "Schedule next startup at:  $(date -d @$1 +'%Y-%m-%d %H:%M:%S')"
  local date=$(date -d "@$1" +"%d")
  local hour=$(date -d "@$1" +"%H")
  local minute=$(date -d "@$1" +"%M")
  local second=$(date -d "@$1" +"%S")
  set_startup_time $date $hour $minute $second
}

setup_on_state()
{
  local res=$(check_sys_and_rtc_time)
  if [ ! -z "$res" ]; then
    log "$res"
    return 1
  fi 
  require_first_alarm_occurrence "$1" || return 1
  log "Schedule next shutdown at: $(date -d @$1 +'%Y-%m-%d %H:%M:%S')"
  local date=$(date -d "@$1" +"%d")
  local hour=$(date -d "@$1" +"%H")
  local minute=$(date -d "@$1" +"%M")
  local second=$(date -d "@$1" +"%S")
  set_shutdown_time $date $hour $minute $second
}

if [ -f $schedule_file ]; then

  if [[ -z $(grep '[^[:space:]]' $schedule_file) ]] ; then
    log 'The schedule script file is empty, clear scheduled startup and shutdown time.'
    clear_startup_time || exit 1
    clear_shutdown_time || exit 1
    exit
  fi

  begin=0
  end=0
  count=0
  while IFS='' read -r line || [[ -n "$line" ]]; do
    cpos=`expr index "$line" \#`
    if [ $cpos != 0 ]; then
      line=${line:0:$cpos-1}
    fi
    line=$(trim "$line")
    if [[ $line == BEGIN* ]]; then
      begin=$(extract_timestamp "$line")
    elif [[ $line == END* ]]; then
      end=$(extract_timestamp "$line")
    elif [ "$line" != "" ]; then
      states[$count]=$(echo $line)
      count=$((count+1))
    fi
  done < $schedule_file

  if [ $begin == 0 ] ; then
    log 'I can not find the begin time in the script...'
  elif [ $end == 0 ] ; then
    log 'I can not find the end time in the script...'
  elif [ $count == 0 ] ; then
    log 'I can not find any state defined in the script.'
  else
    if [ $((cur_time < begin)) == '1' ] ; then
      cur_time=$begin
    fi
    if [ $((cur_time >= end)) == '1' ] ; then
      log 'The schedule script has ended already.'
    else
      schedule_script_interrupted
      interrupted=$?	# should be 0 if scheduled startup is in the future and shutdown is in the pass
      if [ ! -z "$2" ] && [ $interrupted == 0 ] ; then
        log 'Schedule script is interrupted, revising the schedule...'
      fi
      index=0
      found_states=0
      check_time=$begin
      script_duration=0
      found_off=0
      found_on=0
      while [ $found_states != 2 ] && [ $((check_time < end)) == '1' ] ;
      do
        duration=$(extract_duration ${states[$index]})
        check_time=$((check_time+duration))
        if [ $found_off == 0 ] && [[ ${states[$index]} == OFF* ]] ; then
          found_off=1
        fi
        if [ $found_on == 0 ] && [[ ${states[$index]} == ON* ]] ; then
          found_on=1
        fi
        # find the current ON state and incoming OFF state
        if [ $((check_time >= cur_time)) == '1' ] && ([ $found_states == 1 ] || [[ ${states[$index]} == ON* ]]) ; then
          found_states=$((found_states+1))
          if [[ ${states[$index]} == ON* ]]; then
            if [[ ${states[$index]} == *WAIT ]]; then
              log 'Skip scheduling next shutdown, which should be done externally.'
            else
              if [ ! -z "$2" ] && [ $interrupted == 0 ] ; then
                # schedule a shutdown 1 minute before next startup
                setup_on_state $((check_time-duration-60)) || exit 1
              else
                setup_on_state $check_time || exit 1
              fi
            fi
          elif [[ ${states[$index]} == OFF* ]] ; then
            if [[ ${states[$index]} == *WAIT ]]; then
              log 'Skip scheduling next startup, which should be done externally.'
            else
              if [ ! -z "$2" ] && [ $interrupted == 0 ] && [ $index != 0 ] ; then
                # jump back to previous OFF state 
                prev_state=${states[$((index-1))]}
                prev_duration=$(extract_duration $prev_state)
                setup_off_state $((check_time-duration-prev_duration)) || exit 1
              else
                setup_off_state $check_time || exit 1
              fi
            fi
          else
            log "I can not recognize this state: ${states[$index]}"
          fi
        fi
        index=$((index+1))
        if [ $index == $count ] ; then
          index=0
          if [ $script_duration == 0 ] ; then
            if [ $found_off == 0 ] ; then
              log 'I need at least one OFF state in the script.'
              check_time=$end     # skip all remaining cycles
            elif [ $found_on == 0 ] ; then
              log 'I need at least one ON state in the script.'
              check_time=$end     # skip all remaining cycles
            else
              script_duration=$((check_time-begin))
              skip=$((cur_time-check_time))
              skip=$((skip-skip%script_duration))
              check_time=$((check_time+skip))  # skip some useless cycles
            fi
          fi
        fi
      done
    fi
  fi
else
  log "File \"schedule.wpi\" not found, skip running schedule script."
fi

echo '---------------------------------------------------'
