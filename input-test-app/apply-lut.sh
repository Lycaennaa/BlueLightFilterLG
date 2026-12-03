#!/bin/sh
set -eu
umask 077

PROFILE_DIR=/var/lib/webosbrew/blue-light-filter
LUT_1=$PROFILE_DIR/red-only-1-percent.raw
LUT_25=$PROFILE_DIR/red-only-25-percent.raw
LUT_100=$PROFILE_DIR/red-only-100-percent.raw
DB=/mnt/lg/cmn_data/external_pqldb/expert1_profile0_BT709_3D_LUT_DATA
STATE=$PROFILE_DIR/active-state
BACKUP=$PROFILE_DIR/previous.raw
LOCK=$PROFILE_DIR/.toggle-lock
STATE_TMP=$PROFILE_DIR/.state.$$
BACKUP_TMP=$PROFILE_DIR/.backup.$$
HASH_1=f38626808c929bf7efc8b371e39a072a110aa349b7615f3a4fa6667f3a448da6
HASH_25=a8d34dd5e58545e5febdbd7268a3675fb87862c95cf864df9b27a056d27fb78e
HASH_100=58eaed54b06406dc917383a537c97b6dfcba7ee5705c68cb978d7ad55905a4a6
EXPECTED_SIZE=215622
VALUE_COUNT=107811
ADAPTER=luna://com.webos.service.apiadapter/externalpq/setExternalPqData
PQ=luna://com.webos.service.pqcontroller/setExternalPqData
GET_SETTINGS=luna://com.webos.service.apiadapter/settings/getSystemSettings
SET_SETTINGS=luna://com.webos.service.apiadapter/settings/setSystemSettings
CAL_START='{"command":"CAL_START","profileNo":0,"programID":1,"picMode":"expert1"}'
CAL_END='{"command":"CAL_END","profileNo":0,"programID":1}'
cal_active=0

fail() {
    printf 'ERROR: %s\n' "$*" >&2
    exit 1
}

luna_success() {
    uri=$1
    payload=$2
    response=$(luna-send -w 5000 -n 1 -q returnValue "$uri" "$payload" /dev/null 2>&1) || {
        printf 'Luna request failed for %s: %s\n' "$uri" "$response" >&2
        return 1
    }
    if printf '%s' "$response" | grep -Eq '"returnValue"[[:space:]]*:[[:space:]]*true([,}]|$)'; then
        return 0
    fi
    printf 'Luna request failed for %s: %s\n' "$uri" "$response" >&2
    return 1
}

hash_file() {
    digest=$(sha256sum "$1" 2>/dev/null | awk '{print $1}')
    [ "${#digest}" -eq 64 ] || return 1
    printf '%s\n' "$digest"
}

size_file() {
    size=$(wc -c < "$1" | tr -d '[:space:]')
    case "$size" in ''|*[!0-9]*) return 1 ;; esac
    printf '%s\n' "$size"
}

end_calibration() {
    if [ "$cal_active" -eq 1 ]; then
        luna_success "$ADAPTER" "$CAL_END" || return 1
        cal_active=0
    fi
}

lock_held=0

cleanup() {
    if [ "$cal_active" -eq 1 ]; then
        luna_success "$ADAPTER" "$CAL_END" >/dev/null 2>&1 || true
        cal_active=0
    fi
    rm -f "$STATE_TMP" "$BACKUP_TMP"
    if [ "$lock_held" -eq 1 ]; then
        rm -f "$LOCK/pid"
        rmdir "$LOCK" 2>/dev/null || true
    fi
}
trap cleanup 0
trap 'exit 1' HUP INT TERM

apply_profile() {
    raw_path=$1
    expected_hash=$2

    if [ "$cal_active" -eq 1 ]; then
        end_calibration || return 1
    fi
    luna_success "$ADAPTER" "$CAL_START" || return 1
    cal_active=1

    payload=$(printf '{"command":"BT709_3D_LUT_DATA","profileNo":0,"programID":1,"dataCount":%s,"dataType":"unsigned integer16","dataOpt":1,"path":"%s"}' "$VALUE_COUNT" "$raw_path")
    if ! luna_success "$PQ" "$payload"; then
        end_calibration || true
        return 1
    fi
    end_calibration || return 1

    actual_hash=$(hash_file "$DB") || return 1
    actual_size=$(size_file "$DB") || return 1
    [ "$actual_hash" = "$expected_hash" ] && [ "$actual_size" = "$EXPECTED_SIZE" ]
}

read_picture_mode() {
    response=$(luna-send -w 5000 -n 1 -f "$GET_SETTINGS" '{"keys":["pictureMode"],"category":"picture"}' 2>&1) || return 1
    mode=$(printf '%s\n' "$response" | sed -n 's/.*"pictureMode"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' | head -n 1)
    [ -n "$mode" ] || return 1
    case "$mode" in *[!A-Za-z0-9_-]*) return 1 ;; esac
    printf '%s\n' "$mode"
}

set_picture_mode() {
    mode=$1
    case "$mode" in *[!A-Za-z0-9_-]*) return 1 ;; esac
    payload=$(printf '{"category":"picture","settings":{"pictureMode":"%s"}}' "$mode")
    luna_success "$SET_SETTINGS" "$payload"
}

requested_profile=${1:-25}
[ "$#" -le 1 ] || fail 'Pass one profile: 1, 25, 100, or off.'
case "$requested_profile" in
    1|25|100|off) ;;
    *) fail 'Pass one profile: 1, 25, 100, or off.' ;;
esac

select_profile() {
    case "$1" in
        1) LUT=$LUT_1; EXPECTED_HASH=$HASH_1 ;;
        25) LUT=$LUT_25; EXPECTED_HASH=$HASH_25 ;;
        100) LUT=$LUT_100; EXPECTED_HASH=$HASH_100 ;;
        *) return 1 ;;
    esac
}

if [ "$requested_profile" != off ]; then
    select_profile "$requested_profile" || fail 'The requested profile is invalid.'
fi
acquire_lock() {
    if ! mkdir "$LOCK" 2>/dev/null; then
        lock_pid=$(cat "$LOCK/pid" 2>/dev/null || true)
        case "$lock_pid" in
            ''|*[!0-9]*) fail 'Another profile operation holds an unreadable lock.' ;;
        esac
        if kill -0 "$lock_pid" 2>/dev/null; then
            fail 'A profile operation is already running.'
        fi
        rm -f "$LOCK/pid"
        rmdir "$LOCK" 2>/dev/null || fail 'Could not clear a stale profile lock.'
        mkdir "$LOCK" 2>/dev/null || fail 'Another profile operation is already running.'
    fi
    lock_held=1
    printf '%s\n' "$$" > "$LOCK/pid" || fail 'Could not record profile lock owner.'
}

read_state() {
    state_version=
    field2=
    field3=
    field4=
    field5=
    IFS=' ' read -r state_version field2 field3 field4 field5 < "$STATE" || return 1
    case "$state_version" in
        v1)
            active_profile=25
            prior_mode=$field2
            prior_hash=$field3
            prior_size=$field4
            [ -z "$field5" ] || return 1
            ;;
        v2)
            active_profile=$field2
            prior_mode=$field3
            prior_hash=$field4
            prior_size=$field5
            ;;
        *) return 1 ;;
    esac
    case "$active_profile" in 1|25|100) ;; *) return 1 ;; esac
    case "$prior_mode" in ''|*[!A-Za-z0-9_-]*) return 1 ;; esac
    case "$prior_hash" in ''|*[!0-9a-f]*) return 1 ;; esac
    [ "${#prior_hash}" -eq 64 ] && [ "$prior_size" = "$EXPECTED_SIZE" ]
}

write_state() {
    printf 'v2 %s %s %s %s\n' "$active_profile" "$prior_mode" "$prior_hash" "$prior_size" > "$STATE_TMP" || return 1
    mv "$STATE_TMP" "$STATE"
}

verify_backup() {
    [ -f "$BACKUP" ] || return 1
    backup_hash=$(hash_file "$BACKUP") || return 1
    backup_size=$(size_file "$BACKUP") || return 1
    [ "$backup_hash" = "$prior_hash" ] && [ "$backup_size" = "$prior_size" ]
}

apply_selected_profile() {
    if ! apply_profile "$LUT" "$EXPECTED_HASH" && ! apply_profile "$LUT" "$EXPECTED_HASH"; then
        return 1
    fi
    return 0
}

rollback_activation() {
    reason=$1
    rollback_failed=0
    if ! apply_profile "$BACKUP" "$prior_hash"; then
        rollback_failed=1
    fi
    if [ "$prior_mode" != expert1 ] && ! set_picture_mode "$prior_mode"; then
        rollback_failed=1
    fi
    if actual_mode=$(read_picture_mode) && [ "$actual_mode" = "$prior_mode" ]; then
        :
    else
        rollback_failed=1
    fi
    if [ "$rollback_failed" -eq 0 ]; then
        rm -f "$STATE" || fail "$reason; previous state was restored, but its toggle marker remains."
        rm -f "$BACKUP" || true
        fail "$reason; previous LUT and picture mode were restored."
    fi
    fail "$reason; rollback failed, and the saved state remains for another restore attempt."
}

rollback_switch() {
    reason=$1
    restore_lut=$2
    restore_hash=$3
    restore_mode=$4
    rollback_failed=0
    if ! apply_profile "$restore_lut" "$restore_hash"; then
        rollback_failed=1
    fi
    if [ "$restore_mode" != expert1 ] && ! set_picture_mode "$restore_mode"; then
        rollback_failed=1
    fi
    if actual_mode=$(read_picture_mode) && [ "$actual_mode" = "$restore_mode" ]; then
        :
    else
        rollback_failed=1
    fi
    if [ "$rollback_failed" -eq 0 ]; then
        fail "$reason; previous active profile and picture mode were restored."
    fi
    fail "$reason; rollback failed, and the saved toggle state remains for another attempt."
}

disable_profile() {
    apply_profile "$BACKUP" "$prior_hash" || fail 'Could not restore the prior Expert1 LUT; toggle state remains active.'
    if [ "$prior_mode" != expert1 ] && ! set_picture_mode "$prior_mode"; then
        fail "Could not restore picture mode $prior_mode; toggle state remains active."
    fi
    actual_mode=$(read_picture_mode) || fail 'Could not verify the restored picture mode; toggle state remains active.'
    [ "$actual_mode" = "$prior_mode" ] || fail "Picture mode read back as $actual_mode, not $prior_mode; toggle state remains active."
    rm -f "$STATE" || fail 'Profile is restored, but the toggle marker could not be cleared.'
    rm -f "$BACKUP" || true
    printf 'SUCCESS: Profile disabled; restored the prior Expert1 LUT and picture mode %s.\n' "$prior_mode"
}

reapply_profile() {
    select_profile "$requested_profile" || fail 'The requested profile is invalid.'
    apply_selected_profile || fail 'Could not reapply the selected LUT; toggle state remains active.'
    actual_mode=$(read_picture_mode) || fail 'Could not read the current picture mode; toggle state remains active.'
    if [ "$actual_mode" != expert1 ] && ! set_picture_mode expert1; then
        fail 'Could not switch picture mode to Expert1; toggle state remains active.'
    fi
    actual_mode=$(read_picture_mode) || fail 'Could not verify the current picture mode; toggle state remains active.'
    [ "$actual_mode" = expert1 ] || fail "Picture mode read back as $actual_mode, not Expert1; toggle state remains active."
    printf 'SUCCESS: Profile reapplied at %s%%.\n' "$requested_profile"
}

switch_profile() {
    old_profile=$active_profile
    select_profile "$old_profile" || fail 'The saved active profile is invalid.'
    old_lut=$LUT
    old_hash=$EXPECTED_HASH
    switch_prior_mode=$(read_picture_mode) || fail 'Could not read the current picture mode; active profile was not changed.'

    select_profile "$requested_profile" || fail 'The requested profile is invalid.'
    if ! apply_selected_profile; then
        rollback_switch 'Could not apply the selected LUT' "$old_lut" "$old_hash" "$switch_prior_mode"
    fi
    if [ "$switch_prior_mode" != expert1 ] && ! set_picture_mode expert1; then
        rollback_switch 'Could not switch picture mode to Expert1' "$old_lut" "$old_hash" "$switch_prior_mode"
    fi
    actual_mode=$(read_picture_mode) || rollback_switch 'Could not verify the current picture mode' "$old_lut" "$old_hash" "$switch_prior_mode"
    [ "$actual_mode" = expert1 ] || rollback_switch "Picture mode read back as $actual_mode, not Expert1" "$old_lut" "$old_hash" "$switch_prior_mode"

    active_profile=$requested_profile
    if ! write_state; then
        active_profile=$old_profile
        rollback_switch 'Could not save the selected profile state' "$old_lut" "$old_hash" "$switch_prior_mode"
    fi
    printf 'SUCCESS: Profile switched to %s%%; press Blue to restore picture mode %s.\n' "$requested_profile" "$prior_mode"
}

enable_profile() {
    select_profile "$requested_profile" || fail 'The requested profile is invalid.'
    [ -f "$LUT" ] || fail 'The selected LUT file is missing.'
    lut_hash=$(hash_file "$LUT") || fail 'Could not verify the selected LUT file.'
    lut_size=$(size_file "$LUT") || fail 'Could not read the selected LUT file size.'
    [ "$lut_hash" = "$EXPECTED_HASH" ] && [ "$lut_size" = "$EXPECTED_SIZE" ] || fail 'The selected LUT does not match its approved profile.'

    prior_mode=$(read_picture_mode) || fail 'Could not read the current picture mode; nothing was changed.'
    current_hash=$(hash_file "$DB") || fail 'Could not read the current Expert1 LUT hash.'
    current_size=$(size_file "$DB") || fail 'Could not read the current Expert1 LUT size.'
    [ "$current_size" = "$EXPECTED_SIZE" ] || fail 'The current Expert1 LUT has an unexpected size; refusing to overwrite it.'

    if ! cp "$DB" "$BACKUP_TMP"; then
        fail 'Could not back up the current Expert1 LUT; nothing was changed.'
    fi
    backup_hash=$(hash_file "$BACKUP_TMP") || fail 'Could not verify the saved Expert1 LUT.'
    backup_size=$(size_file "$BACKUP_TMP") || fail 'Could not read the saved Expert1 LUT size.'
    if [ "$backup_hash" != "$current_hash" ] || [ "$backup_size" != "$current_size" ]; then
        fail 'The saved Expert1 LUT does not match the current profile; nothing was changed.'
    fi
    mv "$BACKUP_TMP" "$BACKUP" || fail 'Could not finalize the saved Expert1 LUT; nothing was changed.'
    prior_hash=$current_hash
    prior_size=$current_size
    active_profile=$requested_profile
    write_state || fail 'Could not save toggle state; nothing was changed.'

    if ! apply_selected_profile; then
        rollback_activation 'Could not apply the selected LUT'
    fi
    if [ "$prior_mode" != expert1 ] && ! set_picture_mode expert1; then
        rollback_activation 'Could not switch picture mode to Expert1'
    fi
    actual_mode=$(read_picture_mode) || rollback_activation 'Could not verify the current picture mode'
    [ "$actual_mode" = expert1 ] || rollback_activation "Picture mode read back as $actual_mode, not Expert1"
    printf 'SUCCESS: Profile enabled at %s%%; press Blue to restore picture mode %s.\n' "$requested_profile" "$prior_mode"
}

[ -d "$PROFILE_DIR" ] || fail 'The persistent profile directory is missing.'
[ -f "$DB" ] || fail 'The Expert1 BT.709 LUT database is missing.'
acquire_lock

if [ "$requested_profile" = off ]; then
    if [ -e "$STATE" ]; then
        read_state || fail 'The saved toggle state is invalid; refusing to change the profile.'
        verify_backup || fail 'The saved LUT backup is missing or damaged; refusing to change the profile.'
        disable_profile
    else
        printf 'SUCCESS: Profile already disabled.\n'
    fi
elif [ -e "$STATE" ]; then
    read_state || fail 'The saved toggle state is invalid; refusing to change the profile.'
    verify_backup || fail 'The saved LUT backup is missing or damaged; refusing to change the profile.'
    if [ "$requested_profile" = "$active_profile" ]; then
        reapply_profile
    else
        switch_profile
    fi
else
    enable_profile
fi
