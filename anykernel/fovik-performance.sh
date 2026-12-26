#!/system/bin/sh

MODDIR=${0%/*}
PHASE=${1:-boot}
STATE_DIR=/data/adb/fovik-kernel-tune
case "$PHASE" in early|boot) ;; *) exit 2 ;; esac
[ ! -e "$MODDIR/disable" ] && [ ! -e "$MODDIR/remove" ] || exit 0
mkdir -p "$STATE_DIR" && chmod 0700 "$STATE_DIR" || exit 1
STATUS_TMP="$STATE_DIR/$PHASE.status.$$"
trap 'rm -f "$STATUS_TMP"' EXIT
trap 'exit 1' HUP INT TERM
exec 3> "$STATUS_TMP" || exit 1
printf 'kind\ttarget\texpected\tactual\tresult\n' >&3
failures=0

record() {
    printf '%s\t%s\t%s\t%s\t%s\n' "$1" "$2" "$3" "$4" "$5" >&3
}

finish_status() {
    record summary failed_settings 0 "$failures" complete
    exec 3>&-
    mv -f "$STATUS_TMP" "$STATE_DIR/$PHASE.status" || exit 1
    [ "$failures" -eq 0 ]
}

xswapd_ready() {
    local prefix pid build_id notes
    prefix=$1
    [ "$(getprop ro.product.device)" = popsicle ] || return 1
    [ "$(uname -r)" = 6.12.69-android16-6-4k-Z-Fovik-RT ] || return 1
    # Restoring only boot can leave this module paired with an older kernel.
    build_id=$(sed -n 's/^kernelBuildId=//p' "$MODDIR/module.prop")
    case "$build_id" in *[!0-9a-f]*) return 1 ;; esac
    [ "${#build_id}" = 40 ] || return 1
    notes=$(od -An -v -tx1 /sys/kernel/notes | tr -d '[:space:]')
    case "$notes" in
        *040000001400000003000000474e5500"$build_id"*) ;;
        *) return 1 ;;
    esac
    [ "$(getprop persist.sys.xring_extm.enable)" = true ] || return 1
    [ "$(cat /sys/block/zram0/zgroup_enable)" = 1 ] || return 1
    [ "$(cat "$prefix.umrenable")" = 1 ] || return 1
    [ "$(cat "$prefix.stop_swap")" = 0 ] || return 1
    read -r pid < "$prefix.pid" || return 1
    case "$pid" in ''|*[!0-9]*) return 1 ;; esac
    [ "$(cat "/proc/$pid/comm")" = xswapd0 ] || return 1
    # The byte quota can exceed Android sh's signed integer range.
    awk 'NR == 1 && NF == 1 && $1 ~ /^[0-9]+$/ && $1 > 268435456 { ok=1 }
         END { exit !(ok && NR == 1) }' "$prefix.quota"
}

enable_xswapd() {
    local prefix node actual
    prefix=/dev/memcg/memory.xswapd
    node=$prefix.enable
    [ -r "$node" ] || return 0
    actual=$(cat "$node")
    if [ "$actual" = 1 ]; then
        record node "$node" 1 1 already_enabled
        return 0
    fi
    if [ "$actual" != 0 ] || ! xswapd_ready "$prefix" 2>/dev/null; then
        record node "$node" 1 "$actual" skipped
        return 0
    fi
    # Boot once. Subsequent state changes belong to the vendor service.
    if [ -w "$node" ] && [ "$(cat "$node")" = 0 ]; then
        printf '1\n' > "$node"
    fi
    actual=$(cat "$node")
    if [ "$actual" = 1 ]; then
        record node "$node" 1 1 applied
    else
        record node "$node" 1 "$actual" failed
        failures=$((failures + 1))
    fi
}

RESETPROP=
for candidate in /data/adb/ksu/bin/resetprop /data/adb/magisk/resetprop; do
    [ -x "$candidate" ] || continue
    RESETPROP=$candidate
    break
done
[ -n "$RESETPROP" ] || RESETPROP=$(command -v resetprop 2>/dev/null)

set_property() {
    local key value actual
    key=$1
    value=$2
    actual=$(getprop "$key")
    if [ "$actual" != "$value" ]; then
        # post-fs-data is blocking, so property-service triggers run only at late boot.
        case "$PHASE:$key" in
            early:*|boot:ro.*)
                [ -z "$RESETPROP" ] || "$RESETPROP" -n "$key" "$value" 2>/dev/null
                ;;
            *) setprop "$key" "$value" 2>/dev/null ;;
        esac
        actual=$(getprop "$key")
        if [ "$actual" != "$value" ] && [ -n "$RESETPROP" ]; then
            "$RESETPROP" -n "$key" "$value" 2>/dev/null
            actual=$(getprop "$key")
        fi
    fi
    if [ "$actual" = "$value" ]; then
        record property "$key" "$value" "$actual" applied
    else
        record property "$key" "$value" "$actual" failed
        failures=$((failures + 1))
    fi
}

if [ "$PHASE" = boot ]; then
    attempts=0
    until [ "$(getprop sys.boot_completed)" = 1 ] || [ "$attempts" -ge 60 ]; do
        [ ! -e "$MODDIR/disable" ] && [ ! -e "$MODDIR/remove" ] || exit 0
        attempts=$((attempts + 1))
        sleep 2
    done
    if [ "$(getprop sys.boot_completed)" = 1 ]; then
        sleep 5
        record boot sys.boot_completed 1 1 ready
    else
        record boot sys.boot_completed 1 "$(getprop sys.boot_completed)" timeout
        failures=$((failures + 1))
        finish_status
        exit 1
    fi
fi
[ ! -e "$MODDIR/disable" ] && [ ! -e "$MODDIR/remove" ] || exit 0
[ -r "$MODDIR/system.prop" ] || exit 1
# Check the current XRING state before reapplying the late-boot defaults.
if [ "$PHASE" = boot ]; then
    enable_xswapd
fi
while IFS='=' read -r key value; do
    case "$key" in ''|'#'*) continue ;; esac
    set_property "$key" "$value"
done < "$MODDIR/system.prop"

if [ "$PHASE" = boot ]; then
    for module in sched_walt mi_reclaim dwc3_msm; do
        if [ -d "/sys/module/$module" ]; then
            record module "$module" present present loaded
        else
            record module "$module" present '' unavailable
        fi
    done
    for policy in /sys/devices/system/cpu/cpufreq/policy*/scaling_governor; do
        [ -r "$policy" ] || continue
        record governor "$policy" '' "$(cat "$policy")" observed
    done
    for udc in /sys/class/udc/*; do
        [ -d "$udc" ] || continue
        record usb "$udc/maximum_speed" '' "$(cat "$udc/maximum_speed" 2>/dev/null)" observed
        record usb "$udc/current_speed" '' "$(cat "$udc/current_speed" 2>/dev/null)" observed
    done
fi
finish_status
