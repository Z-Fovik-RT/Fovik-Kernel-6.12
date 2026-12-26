"""Run under WSL with Python's unittest and BusyBox. All writes use temporary fixtures."""

import csv
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import pack


MOCK_TOOL = r'''#!/usr/bin/python3
import json, os, signal
from pathlib import Path
import subprocess, sys
tool = Path(sys.argv[0]).name
args = sys.argv[1:]
log = Path(os.environ['CALL_LOG'])
with log.open('a') as stream:
    stream.write(tool + ' ' + ' '.join(args) + '\n')
database = Path(os.environ['PROP_DB'])
values = json.loads(database.read_text())
if tool == 'getprop':
    key = args[0]
    if key == 'sys.boot_completed':
        count = values.get('_boot_reads', 0) + 1
        values['_boot_reads'] = count
        if count > int(os.environ.get('BOOT_READY_AFTER', '0')):
            values[key] = '1'
        database.write_text(json.dumps(values))
    print(values.get(key, ''))
elif tool in ('setprop', 'resetprop'):
    if args and args[0] == '-n':
        args = args[1:]
    key, value = args
    if key == os.environ.get('FAIL_PROPERTY'):
        sys.exit(1)
    if tool == 'setprop' and key.startswith('ro.'):
        sys.exit(1)
    values[key] = value
    database.write_text(json.dumps(values))
elif tool == 'sleep' or tool == 'chown':
    pass
elif tool == 'uname':
    print('6.12.69-android16-6-4k-Z-Fovik-RT')
elif tool == 'cp':
    if os.environ.get('FAIL_COPY') and args[0].endswith('/service.sh'):
        sys.exit(1)
    sys.exit(subprocess.call(['/usr/bin/cp', *args]))
elif tool == 'mv':
    marker = Path(os.environ['MOCK_FAILURE_MARKER'])
    if os.environ.get('FAIL_RENAME') and not marker.exists() and any('-stage.' in arg for arg in args):
        marker.touch()
        sys.exit(1)
    if os.environ.get('SIGNAL_AFTER_RENAME') and not marker.exists() and any('-stage.' in arg for arg in args):
        status = subprocess.call(['/usr/bin/mv', *args])
        marker.touch()
        os.kill(os.getppid(), signal.SIGTERM)
        sys.exit(status)
    sys.exit(subprocess.call(['/usr/bin/mv', *args]))
elif tool == 'rm':
    if os.environ.get('FAIL_REMOVE') and args[-1].endswith('/modules/fovik-kernel-tune'):
        sys.exit(1)
    sys.exit(subprocess.call(['/usr/bin/rm', *args]))
'''


@unittest.skipUnless(shutil.which('busybox'), 'Run these shell regressions under WSL with BusyBox.')
class BootTuningTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='fovik-tuning-', dir='/dev/shm')
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name)
        self.adb = self.base / 'adb'
        self.adb.mkdir()
        (self.adb / 'ksu').mkdir()
        self.module = self.base / 'module'
        self.module.mkdir()
        self.bin = self.base / 'bin'
        self.bin.mkdir()
        executable = self.bin / 'mock-tool'
        executable.write_text(MOCK_TOOL)
        executable.chmod(0o755)
        for name in ('getprop', 'setprop', 'resetprop', 'sleep', 'chown', 'cp', 'uname', 'mv', 'rm'):
            (self.bin / name).symlink_to(executable)
        self.database = self.base / 'props.json'
        self.database.write_text(json.dumps({'sys.haptic.lowPowerMode': 'true',
                                             'ro.odm.mm.vibrator.lowPowerMode': 'true'}))
        self.log = self.base / 'calls.log'
        self.environment = {**os.environ, 'PATH': f'{self.bin}:/usr/bin:/bin',
                            'PROP_DB': str(self.database), 'CALL_LOG': str(self.log),
                            'MOCK_FAILURE_MARKER': str(self.base / 'failed-once')}
        for name in ('module.prop', 'system.prop', 'post-fs-data.sh', 'service.sh', 'fovik-performance.sh'):
            data = (pack.PACKAGE_DIR / name).read_text()
            data = data.replace('/data/adb', str(self.adb))
            data = data.replace('/dev/memcg/', str(self.base / 'memcg') + '/')
            data = data.replace('/sys/', str(self.base / 'sys') + '/')
            data = data.replace('/proc/', str(self.base / 'proc') + '/')
            data = data.replace('/system/bin/sh', '/bin/sh')
            (self.module / name).write_text(data)

    def run_shell(self, path, *arguments, **environment):
        return subprocess.run(['busybox', 'ash', str(path), *arguments],
                              env={**self.environment, **environment},
                              cwd=path.parent, text=True, capture_output=True, timeout=20)

    def status(self, phase):
        with (self.adb / 'fovik-kernel-tune' / f'{phase}.status').open() as stream:
            return list(csv.DictReader(stream, delimiter='\t'))

    def test_early_entry_uses_resetprop_without_waiting(self):
        result = self.run_shell(self.module / 'post-fs-data.sh')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn('setprop ', self.log.read_text().replace('resetprop ', ''))
        self.assertNotIn('sleep ', self.log.read_text())
        rows = [row for row in self.status('early') if row['kind'] == 'property']
        self.assertEqual(len(rows), len(pack.PERFORMANCE_PROPERTIES))
        self.assertTrue(all(row['result'] == 'applied' for row in rows))
        values = json.loads(self.database.read_text())
        for key, value in pack.PERFORMANCE_PROPERTIES.items():
            self.assertEqual(values.get(key), value)

    def test_service_waits_then_applies_defaults(self):
        result = self.run_shell(self.module / 'service.sh', BOOT_READY_AFTER='2')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('sleep 2', self.log.read_text())
        self.assertIn('sleep 5', self.log.read_text())
        rows = self.status('boot')
        self.assertEqual({row['target']: row['actual'] for row in rows
                          if row['kind'] == 'property'}, pack.PERFORMANCE_PROPERTIES)
        self.assertNotIn('node', {row['kind'] for row in rows})

    def xswapd_fixture(self):
        values = json.loads(self.database.read_text())
        values['ro.product.device'] = 'popsicle'
        values['persist.sys.xring_extm.enable'] = 'true'
        self.database.write_text(json.dumps(values))
        build_id = '0123456789abcdefabcd' * 2
        with (self.module / 'module.prop').open('a') as metadata:
            metadata.write(f'kernelBuildId={build_id}\n')
        notes = self.base / 'sys/kernel/notes'
        notes.parent.mkdir(parents=True)
        notes.write_bytes(bytes.fromhex('040000001400000003000000474e5500' + build_id))
        files = {'sys/block/zram0/zgroup_enable': '1', 'proc/526/comm': 'xswapd0',
                 'memcg/memory.xswapd.enable': '0', 'memcg/memory.xswapd.pid': '526',
                 'memcg/memory.xswapd.stop_swap': '0', 'memcg/memory.xswapd.umrenable': '1',
                 'memcg/memory.xswapd.quota': '3804889088'}
        for name, value in files.items():
            path = self.base / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(value + '\n')
        return self.base / 'memcg/memory.xswapd.enable'

    def test_xswapd_boot_only_and_idempotent(self):
        node = self.xswapd_fixture()
        self.assertEqual(self.run_shell(self.module / 'post-fs-data.sh').returncode, 0)
        self.assertEqual(node.read_text(), '0\n')
        for expected in ('applied', 'already_enabled'):
            result = self.run_shell(self.module / 'service.sh')
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(node.read_text(), '1\n')
            rows = [r for r in self.status('boot') if r['target'] == str(node)]
            self.assertEqual([r['result'] for r in rows], [expected])
        self.assertEqual(node.with_suffix('.quota').read_text(), '3804889088\n')

    def test_xswapd_skips_restored_kernel_and_unreadable_notes(self):
        node = self.xswapd_fixture()
        notes = self.base / 'sys/kernel/notes'
        notes.write_bytes(bytes.fromhex('040000001400000003000000474e5500' + 'ab' * 20))
        for case in ('previous', 'absent'):
            with self.subTest(case=case):
                if case == 'absent':
                    notes.unlink()
                result = self.run_shell(self.module / 'service.sh')
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(node.read_text(), '0\n')
                self.assertTrue(any(r['result'] == 'skipped' for r in self.status('boot')))

    def test_xswapd_skips_xring_disabled_at_boot_completion(self):
        node = self.xswapd_fixture()
        values = json.loads(self.database.read_text())
        values['persist.sys.xring_extm.enable'] = 'false'
        self.database.write_text(json.dumps(values))
        result = self.run_shell(self.module / 'service.sh')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(node.read_text(), '0\n')
        self.assertTrue(any(r['result'] == 'skipped' for r in self.status('boot')))

    def test_xswapd_respects_vendor_controls(self):
        node = self.xswapd_fixture()
        for name, value in [('stop_swap', '1'), ('umrenable', '0'), ('pid', '527'),
                            ('quota', '268435456'), ('quota', 'invalid')]:
            with self.subTest(name=name, value=value):
                control = node.with_suffix('.' + name)
                original = control.read_text()
                control.write_text(value + '\n')
                result = self.run_shell(self.module / 'service.sh')
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(node.read_text(), '0\n')
                rows = [r for r in self.status('boot') if r['target'] == str(node)]
                self.assertEqual([r['result'] for r in rows], ['skipped'])
                control.write_text(original)

    def test_property_failure_is_visible(self):
        result = self.run_shell(self.module / 'post-fs-data.sh', FAIL_PROPERTY='ro.audio.ullunique')
        self.assertEqual(result.returncode, 1)
        row = next(row for row in self.status('early') if row['target'] == 'ro.audio.ullunique')
        self.assertEqual(row['result'], 'failed')

    def test_service_reapplies_vendor_overrides(self):
        self.assertEqual(self.run_shell(self.module / 'post-fs-data.sh').returncode, 0)
        values = json.loads(self.database.read_text())
        values['sys.haptic.lowPowerMode'] = 'true'
        values['ro.odm.mm.vibrator.lowPowerMode'] = 'true'
        self.database.write_text(json.dumps(values))
        result = self.run_shell(self.module / 'service.sh')
        self.assertEqual(result.returncode, 0, result.stderr)
        values = json.loads(self.database.read_text())
        self.assertEqual(values['sys.haptic.lowPowerMode'], 'false')
        self.assertEqual(values['ro.odm.mm.vibrator.lowPowerMode'], 'false')

    def test_boot_wait_is_bounded(self):
        result = self.run_shell(self.module / 'service.sh', BOOT_READY_AFTER='999')
        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.log.read_text().count('sleep 2\n'), 60)
        self.assertTrue(any(row['result'] == 'timeout' for row in self.status('boot')))
        self.assertFalse(any(row['kind'] == 'property' for row in self.status('boot')))
        self.assertNotIn('resetprop ', self.log.read_text())
        self.assertNotIn('setprop ', self.log.read_text())

    def test_disabled_module_exits_before_mutations(self):
        (self.module / 'disable').touch()
        result = self.run_shell(self.module / 'service.sh')
        self.assertEqual(result.returncode, 0)
        self.assertFalse((self.adb / 'fovik-kernel-tune').exists())
        self.assertFalse(self.log.exists())

    def installer_fixture(self, old=False, pending=False):
        package = self.base / 'package'
        package.mkdir()
        for name in ('module.prop', 'system.prop', 'post-fs-data.sh', 'service.sh', 'fovik-performance.sh'):
            shutil.copyfile(pack.PACKAGE_DIR / name, package / name)
        source = (pack.PACKAGE_DIR / 'anykernel.sh').read_text().replace('/data/adb', str(self.adb))
        (package / 'anykernel.sh').write_text(source)
        (package / 'Image').write_bytes(b'fixture')
        (package / 'tools').mkdir()
        (package / 'tools/ak3-core.sh').write_text('''
AKHOME=$PWD
export AKHOME
ui_print() { printf '%s\\n' "$*"; }
abort() { ui_print "$*"; exit 1; }
split_boot() { [ "$FAIL_AT" != split ] || abort 'split failed'; }
flash_boot() { [ "$FAIL_AT" != flash ] || abort 'flash failed'; }
''')
        (package / 'fovik-boot.sh').write_text('''
fovik_prepare_kernel_dtb() { [ "$FAIL_AT" != prepare ]; }
''')
        active = self.adb / 'modules/fovik-kernel-tune'
        candidate = self.adb / 'modules_update/fovik-kernel-tune'
        for path, present, marker in ((active, old, 'old-active'), (candidate, pending, 'old-pending')):
            if present:
                path.mkdir(parents=True)
                (path / 'module.prop').write_text('id=fovik-kernel-tune\n')
                (path / 'sentinel').write_text(marker)
        return package, active, candidate

    def test_first_module_install_and_reinstall(self):
        package, active, _ = self.installer_fixture()
        for unused in range(2):
            result = self.run_shell(package / 'anykernel.sh')
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertTrue((active / 'skip_mount').exists())
            for name in ('module.prop', 'system.prop', 'post-fs-data.sh', 'service.sh', 'fovik-performance.sh'):
                self.assertEqual((active / name).read_bytes(), (package / name).read_bytes())
            self.assertEqual((active / 'service.sh').stat().st_mode & 0o777, 0o755)
        self.assertEqual(list(self.adb.glob('.fovik-kernel-tune-*')), [])

    def test_failed_install_restores_active_and_pending(self):
        package, active, candidate = self.installer_fixture(old=True, pending=True)
        (active / 'disable').touch()
        for failure in ('split', 'prepare', 'flash'):
            result = self.run_shell(package / 'anykernel.sh', FAIL_AT=failure)
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertEqual((active / 'sentinel').read_text(), 'old-active')
            self.assertEqual((candidate / 'sentinel').read_text(), 'old-pending')
            self.assertTrue((active / 'disable').exists())
            self.assertEqual(list(self.adb.glob('.fovik-kernel-tune-*')), [])

    def boot_fixture(self):
        """Run the packaged split_boot and flash_boot against a small RAM-backed file."""
        package, active, pending = self.installer_fixture(old=True, pending=True)
        (active / 'disable').touch()
        (pending / 'remove').touch()
        (package / 'boot_a').write_bytes(b'A' * 16384)
        (package / 'Image').write_bytes(b'B' * 16384)
        core = (pack.PACKAGE_DIR / 'tools/ak3-core.sh').read_text()
        core = core.replace('/data/adb', str(self.adb))
        self.assertTrue(core.rstrip().endswith('setup_ak;'))
        # Replace device discovery, MagiskBoot and block ioctls only. Guard all dd targets.
        core = core.rstrip().removesuffix('setup_ak;') + r'''
BLOCK="$AKHOME/boot_a"
SLOT=_a
[ "$FAIL_AT" != slot ] || SLOT=_b
ui_print() { printf '%s\n' "$*"; }
blockdev() {
    [ "$2" = "$BLOCK" ] || exit 90
    case "$1" in
        --getsize64) busybox wc -c < "$BLOCK" ;;
        --setrw) return 0 ;;
        *) exit 91 ;;
    esac
}
magiskboot() {
    [ "$1" = repack ] || return 0
    cat kernel > "$AKHOME/boot-new.img"
    [ "$FAIL_AT" != stale ] || printf X > "$BOOTIMG"
    [ "$FAIL_AT" != changed ] || printf X | busybox dd of="$BLOCK" conv=notrunc 2>/dev/null
    return 0
}
dd() {
    if [ "$1" = "if=$BLOCK" ] && [ "$2" = "of=$BOOTIMG" ]; then
        busybox dd "$@"
        return
    fi
    printf '%s\n' "$*" >> "$AKHOME/writes"
    [ "$2" = "of=$BLOCK" ] && [ "$4" = conv=fsync ] || exit 92
    if [ "$1" = "if=$BOOTIMG" ]; then
        [ "$FAIL_AT" != restore ] || return 1
        busybox dd "$@"
        return
    fi
    [ "$1" = if=boot-new.img ] || exit 93
    case "$FAIL_AT" in
        short|restore)
            busybox dd if=boot-new.img of="$BLOCK" count=1 conv=notrunc,fsync
            return 1 ;;
        corrupt)
            busybox dd "$@" && printf X | busybox dd of="$BLOCK" bs=1 seek=16383 conv=notrunc,fsync ;;
        signal) busybox dd "$@" && kill -TERM "$$" ;;
        *) busybox dd "$@" ;;
    esac
}
'''
        (package / 'tools/ak3-core.sh').write_text(core)
        with (package / 'fovik-boot.sh').open('a') as helper:
            helper.write('fovik_validate_boot() { return 0; }\n')
        return package, active, pending

    def test_boot_full_write_once(self):
        package, active, pending = self.boot_fixture()
        result = self.run_shell(package / 'anykernel.sh')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((package / 'boot_a').read_bytes(), (package / 'Image').read_bytes())
        self.assertEqual(len((package / 'writes').read_text().splitlines()), 1)
        self.assertFalse(pending.exists())
        self.assertTrue((active / 'remove').exists())
        self.assertTrue((active / 'disable').exists())

    def test_boot_rejects_wrong_slot_size_and_changed_backup_before_write(self):
        package, active, pending = self.boot_fixture()
        for fault, size in [('slot', 16384), ('small', 16383), ('large', 16385),
                            ('stale', 16384), ('changed', 16384)]:
            with self.subTest(fault=fault):
                (package / 'Image').write_bytes(b'B' * size)
                result = self.run_shell(package / 'anykernel.sh', FAIL_AT=fault)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertFalse((package / 'writes').exists())
                self.assertEqual((active / 'sentinel').read_text(), 'old-active')
                self.assertEqual((pending / 'sentinel').read_text(), 'old-pending')

    def test_boot_write_failure_restores_image_and_both_modules(self):
        package, active, pending = self.boot_fixture()
        for fault in ('short', 'corrupt', 'signal', 'restore'):
            with self.subTest(fault=fault):
                (package / 'writes').write_text('')
                result = self.run_shell(package / 'anykernel.sh', FAIL_AT=fault)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertEqual(len((package / 'writes').read_text().splitlines()), 2)
                self.assertEqual((active / 'sentinel').read_text(), 'old-active')
                self.assertEqual((pending / 'sentinel').read_text(), 'old-pending')
                self.assertTrue((active / 'disable').exists())
                self.assertTrue((pending / 'remove').exists())
                if fault == 'restore':
                    copies = list(self.adb.glob('.fovik-boot-recovery.*/boot.img'))
                    self.assertEqual(len(copies), 1)
                    self.assertIn(str(copies[0]), result.stdout)
                    self.assertEqual(copies[0].stat().st_mode & 0o777, 0o600)
                    self.assertEqual(copies[0].read_bytes(), b'A' * 16384)
                else:
                    self.assertIn('Original boot restored and verified.', result.stdout)
                    self.assertEqual((package / 'boot_a').read_bytes(), b'A' * 16384)

    def test_copy_failure_does_not_change_existing_module(self):
        package, active, candidate = self.installer_fixture(old=True, pending=True)
        result = self.run_shell(package / 'anykernel.sh', FAIL_COPY='1')
        self.assertEqual(result.returncode, 1)
        self.assertEqual((active / 'sentinel').read_text(), 'old-active')
        self.assertEqual((candidate / 'sentinel').read_text(), 'old-pending')

    def test_activation_failure_restores_both_module_directories(self):
        package, active, candidate = self.installer_fixture(old=True, pending=True)
        result = self.run_shell(package / 'anykernel.sh', FAIL_RENAME='1')
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual((active / 'sentinel').read_text(), 'old-active')
        self.assertEqual((candidate / 'sentinel').read_text(), 'old-pending')

    def test_success_consumes_pending_and_preserves_disable_remove(self):
        package, active, candidate = self.installer_fixture(old=True, pending=True)
        (active / 'disable').touch()
        (candidate / 'remove').touch()
        result = self.run_shell(package / 'anykernel.sh')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue((active / 'disable').exists())
        self.assertTrue((active / 'remove').exists())
        self.assertFalse(candidate.exists())

    def test_signal_after_activation_restores_previous_module(self):
        package, active, candidate = self.installer_fixture(old=True, pending=True)
        result = self.run_shell(package / 'anykernel.sh', SIGNAL_AFTER_RENAME='1')
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual((active / 'sentinel').read_text(), 'old-active')
        self.assertEqual((candidate / 'sentinel').read_text(), 'old-pending')
        self.assertFalse((active / 'active').exists())

    def test_removal_failure_retains_recovery_without_nesting(self):
        package, active, candidate = self.installer_fixture(old=True, pending=True)
        result = self.run_shell(package / 'anykernel.sh', FAIL_AT='flash', FAIL_REMOVE='1')
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        backups = list(self.adb.glob('.fovik-kernel-tune-backup.*'))
        self.assertEqual(len(backups), 1)
        self.assertEqual((backups[0] / 'active/sentinel').read_text(), 'old-active')
        self.assertEqual((backups[0] / 'pending/sentinel').read_text(), 'old-pending')
        self.assertFalse((active / 'active').exists())
        self.assertIn(str(backups[0]), result.stdout)

    def test_symlink_module_target_is_rejected_without_writes(self):
        package, active, _ = self.installer_fixture()
        active.parent.mkdir(parents=True)
        victim = self.base / 'unrelated'
        victim.mkdir()
        active.symlink_to(victim)
        result = self.run_shell(package / 'anykernel.sh')
        self.assertEqual(result.returncode, 1)
        self.assertEqual(list(victim.iterdir()), [])


class PackageContractTests(unittest.TestCase):
    def test_module_identifies_main_kernel_among_vdso_build_ids(self):
        note = bytes.fromhex('040000001400000003000000474e5500')
        vdso = note + b'v' * 20
        lto = bytes.fromhex('0600000004000000010100004c696e757800000000000000')
        main = lto + note + b'k' * 20
        files = pack.read_package_files(vdso + vdso + main)
        self.assertIn(b'kernelBuildId=' + b'6b' * 20 + b'\n', files['module.prop'])
        for image in (vdso, main + main, main[:-1]):
            with self.assertRaises(ValueError):
                pack.kernel_build_id(image)

    def test_current_payload_passes(self):
        files = pack.read_package_files()
        self.assertIn('post-fs-data.sh', files)
        self.assertIn('post-fs-data.sh', pack.EXECUTABLE_FILES)

    def test_invalid_newline_default_and_entry_point_are_rejected(self):
        temporary_root = '/dev/shm' if Path('/dev/shm').exists() else None
        with tempfile.TemporaryDirectory(prefix='fovik-pack-', dir=temporary_root) as temporary:
            directory = Path(temporary)
            for name in pack.PACKAGE_FILES:
                destination = directory / name
                destination.parent.mkdir(parents=True, exist_ok=True)
                data = (pack.PACKAGE_DIR / name).read_bytes() if name.endswith(('.sh', '.prop')) else b'fixture'
                destination.write_bytes(data)
            changes = (('service.sh', b'#!/system/bin/sh\r\n'),
                       ('system.prop', b'ro.audio.ullunique=false\n'),
                       ('post-fs-data.sh', b'#!/system/bin/sh\nexit 0\n'))
            with patch.object(pack, 'PACKAGE_DIR', directory):
                for name, bad_data in changes:
                    target = directory / name
                    original = target.read_bytes()
                    target.write_bytes(bad_data)
                    with self.assertRaises(ValueError, msg=name):
                        pack.read_package_files()
                    target.write_bytes(original)


if __name__ == '__main__':
    unittest.main()
