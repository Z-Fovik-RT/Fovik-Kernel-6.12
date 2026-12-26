#!/sbin/sh

properties() { '
kernel.string=Fovik Kernel by Z-Fovik-RT
do.devicecheck=1
do.modules=0
do.systemless=0
do.cleanup=1
do.cleanuponabort=1
device.name1=popsicle
supported.versions=
supported.patchlevels=
supported.vendorpatchlevels=
'; }

BLOCK=boot
IS_SLOT_DEVICE=1
SLOT_SELECT=active
RAMDISK_COMPRESSION=auto
PATCH_VBMETA_FLAG=0
NO_MAGISK_CHECK=1
NO_VBMETA_PARTITION_PATCH=1

. tools/ak3-core.sh
. "$AKHOME/fovik-boot.sh" || abort "Cannot load boot image checks."

release=$(uname -r)
case "$release" in
    6.12.69-android16-6|6.12.69-android16-6-*) ;;
    *) abort "Running kernel must match 6.12.69-android16-6." ;;
esac

page_kib=$(awk '$1 == "KernelPageSize:" { print $2; exit }' /proc/self/smaps)
[ "$page_kib" = 4 ] || abort "Unable to confirm a 4 KiB kernel page size."
[ -s "$AKHOME/Image" ] || abort "Kernel Image is missing."

FOVIK_MODULE_DIR=/data/adb/modules/fovik-kernel-tune
FOVIK_MODULE_PENDING=/data/adb/modules_update/fovik-kernel-tune
FOVIK_MODULE_FILES="module.prop system.prop post-fs-data.sh service.sh fovik-performance.sh"
FOVIK_MODULE_STAGE=
FOVIK_MODULE_BACKUP=
FOVIK_MODULE_ACTIVE=
FOVIK_INSTALL_COMPLETE=

fovik_finish_install() {
    local status
    status=$1
    trap - EXIT
    trap '' HUP INT TERM
    if [ "$FOVIK_INSTALL_COMPLETE" != 1 ] && [ "$FOVIK_MODULE_BACKUP" ]; then
        if [ "$FOVIK_MODULE_ACTIVE" = 1 ]; then
            if ! rm -rf "$FOVIK_MODULE_DIR" || [ -e "$FOVIK_MODULE_DIR" ] || [ -L "$FOVIK_MODULE_DIR" ]; then
                ui_print "Cannot remove the incomplete module. Recovery files retained at $FOVIK_MODULE_BACKUP"
                exit 1
            fi
        fi
        if [ -d "$FOVIK_MODULE_BACKUP/active" ]; then
            [ ! -e "$FOVIK_MODULE_DIR" ] && [ ! -L "$FOVIK_MODULE_DIR" ] &&
                mv -T "$FOVIK_MODULE_BACKUP/active" "$FOVIK_MODULE_DIR" || status=1
        fi
        if [ -d "$FOVIK_MODULE_BACKUP/pending" ]; then
            [ ! -e "$FOVIK_MODULE_PENDING" ] && [ ! -L "$FOVIK_MODULE_PENDING" ] &&
                mv -T "$FOVIK_MODULE_BACKUP/pending" "$FOVIK_MODULE_PENDING" || status=1
        fi
        if [ -d "$FOVIK_MODULE_BACKUP/active" ] || [ -d "$FOVIK_MODULE_BACKUP/pending" ]; then
            ui_print "Tuning module recovery files retained at $FOVIK_MODULE_BACKUP"
            exit 1
        fi
    fi
    [ -z "$FOVIK_MODULE_STAGE" ] || rm -rf "$FOVIK_MODULE_STAGE"
    [ -z "$FOVIK_MODULE_BACKUP" ] || rm -rf "$FOVIK_MODULE_BACKUP"
    exit "$status"
}

fovik_stage_tuning_module() {
    local existing file flag
    [ -d /data/adb ] && [ -w /data/adb ] || abort "Root module storage is unavailable."
    if [ -z "${KSU:-}" ] && [ ! -x /data/adb/ksud ] && [ ! -x /data/adb/ksu/bin/ksud ] &&
       [ ! -d /data/adb/ksu ] && [ ! -d /data/adb/magisk ]; then
        abort "An installed KernelSU, SukiSU, or Magisk boot service is required."
    fi
    mkdir -p /data/adb/modules || abort "Cannot prepare root module storage."
    for existing in "$FOVIK_MODULE_DIR" "$FOVIK_MODULE_PENDING"; do
        [ ! -L "$existing" ] || abort "The Fovik module path is a symbolic link."
        if [ -e "$existing" ]; then
            [ -d "$existing" ] && [ ! -L "$existing/module.prop" ] &&
                grep -qx 'id=fovik-kernel-tune' "$existing/module.prop" ||
                abort "Existing Fovik module metadata could not be verified."
        fi
    done
    FOVIK_MODULE_STAGE=$(mktemp -d /data/adb/.fovik-kernel-tune-stage.XXXXXX) ||
        abort "Cannot stage the Fovik module."
    FOVIK_MODULE_BACKUP=$(mktemp -d /data/adb/.fovik-kernel-tune-backup.XXXXXX) ||
        abort "Cannot prepare module rollback."
    for file in $FOVIK_MODULE_FILES; do
        cp "$AKHOME/$file" "$FOVIK_MODULE_STAGE/$file" &&
            cmp -s "$AKHOME/$file" "$FOVIK_MODULE_STAGE/$file" ||
            abort "Cannot stage or verify $file."
        chmod 0644 "$FOVIK_MODULE_STAGE/$file" || abort "Cannot set module file permissions."
    done
    : > "$FOVIK_MODULE_STAGE/skip_mount" || abort "Cannot set the script-only module flag."
    chmod 0644 "$FOVIK_MODULE_STAGE/skip_mount" || abort "Cannot set the module flag permissions."
    chmod 0755 "$FOVIK_MODULE_STAGE" "$FOVIK_MODULE_STAGE/post-fs-data.sh" \
        "$FOVIK_MODULE_STAGE/service.sh" "$FOVIK_MODULE_STAGE/fovik-performance.sh" ||
        abort "Cannot set module script permissions."
    chown -R 0:0 "$FOVIK_MODULE_STAGE" || abort "Cannot set module ownership."
    for flag in disable remove; do
        if [ -e "$FOVIK_MODULE_DIR/$flag" ] || [ -e "$FOVIK_MODULE_PENDING/$flag" ]; then
            : > "$FOVIK_MODULE_STAGE/$flag" || abort "Cannot retain the module's $flag state."
        fi
    done
}

fovik_activate_tuning_module() {
    if [ -d "$FOVIK_MODULE_PENDING" ]; then
        mv "$FOVIK_MODULE_PENDING" "$FOVIK_MODULE_BACKUP/pending" ||
            abort "Cannot retain the pending Fovik module."
    fi
    if [ -d "$FOVIK_MODULE_DIR" ]; then
        mv "$FOVIK_MODULE_DIR" "$FOVIK_MODULE_BACKUP/active" ||
            abort "Cannot retain the previous Fovik module."
    fi
    FOVIK_MODULE_ACTIVE=1
    mv -T "$FOVIK_MODULE_STAGE" "$FOVIK_MODULE_DIR" || abort "Cannot activate the Fovik module."
    FOVIK_MODULE_STAGE=
}

trap 'fovik_finish_install "$?"' EXIT
trap 'exit 1' HUP INT TERM
fovik_stage_tuning_module
split_boot
fovik_prepare_kernel_dtb || abort "Unable to prepare the kernel layout."
fovik_activate_tuning_module
flash_boot
FOVIK_INSTALL_COMPLETE=1
ui_print "Fovik tuning module installed. Settings and readback run during the next boot."
