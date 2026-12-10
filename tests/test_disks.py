"""Every file system that holds data: the node readers, the hub's per-mount list and one disk alert per mount."""
from pathlib import Path
import tempfile
import types
import unittest
from unittest.mock import patch

import support  # noqa: F401  (import paths)

import alerts
import prepare_node
import read_node
from alerts import AlertStore
from tracker_backend import TrackerStore, filesystems, main_disk, sanitize_glances

NOW = 1796256000.0
TB = 2**40

PROC_MOUNTS = """\
/dev/nvme0n1p2 / ext4 rw,relatime 0 0
proc /proc proc rw,nosuid 0 0
tmpfs /run tmpfs rw,nosuid 0 0
/dev/nvme0n1p1 /boot/efi vfat rw 0 0
/dev/sda1 /srv/dev-disk-by-uuid-5f2a ext4 rw 0 0
/dev/sda1 /export/data ext4 rw 0 0
tank /mnt/tank zfs rw,xattr 0 0
tank/media /mnt/tank/media zfs rw,xattr 0 0
tank/media@daily /mnt/tank/media/.zfs/snapshot/daily zfs ro 0 0
disk1:disk2 /mnt/pool fuse.mergerfs rw 0 0
shfs /mnt/user fuse.shfs rw 0 0
overlay /var/lib/docker/overlay2/abc/merged overlay rw 0 0
/dev/sdb1 /var/lib/docker btrfs rw 0 0
/dev/mapper/x /var/lib/docker/devicemapper/mnt/abc xfs rw 0 0
/dev/loop3 /snap/core/123 squashfs ro 0 0
server:/export /mnt/nfs nfs4 rw 0 0
/dev/sdc1 /run/media/me/USB exfat rw 0 0
/dev/sdd1 /mnt/My\\040Disk ext4 rw 0 0
/dev/sde1 /mnt/archive ext4 ro,relatime 0 0
/dev/loop20 /var/lib/incus/storage-pools/default btrfs rw,relatime,space_cache=v2 0 0
/dev/loop20 /var/lib/incus/storage-pools/default/containers/web btrfs rw,relatime 0 0
/dev/sdf1 /var/lib/incus/devices/web/disk.data ext4 rw 0 0
"""

MAC_MOUNT = """\
/dev/disk3s1s1 on / (apfs, sealed, local, read-only, journaled)
devfs on /dev (devfs, local, nobrowse)
/dev/disk3s6 on /System/Volumes/VM (apfs, local, noexec, journaled, noatime, nobrowse)
/dev/disk3s5 on /System/Volumes/Data (apfs, local, journaled, nobrowse, protect)
map auto_home on /System/Volumes/Data/home (autofs, automounted, nobrowse)
/dev/disk5s1 on /Volumes/Backup (apfs, local, nodev, nosuid, journaled, noowners)
/dev/disk6s1 on /Volumes/Installer (hfs, local, nodev, nosuid, read-only, noowners, quarantine, mounted by me)
//me@nas/share on /Volumes/share (smbfs, nodev, nosuid, mounted by me)
"""


def fake_statvfs(numbers):
    """os.statvfs for made-up mounts: {mount: (blocks, free blocks)} with 1 KiB blocks."""
    def statvfs(path):
        if path not in numbers:
            raise FileNotFoundError(path)
        blocks, free = numbers[path]
        return types.SimpleNamespace(f_blocks=blocks, f_bfree=free, f_bavail=free, f_files=1000, f_ffree=500, f_frsize=1024)
    return statvfs


class NodeReaderTests(unittest.TestCase):
    def test_linux_lists_data_file_systems_and_skips_the_rest(self):
        mounts = read_node.linux_mounts(PROC_MOUNTS)
        self.assertEqual([m for m, _, _ in mounts], ["/", "/boot/efi", "/srv/dev-disk-by-uuid-5f2a", "/export/data", "/mnt/tank",
                                                     "/mnt/tank/media", "/mnt/pool", "/mnt/user", "/var/lib/docker", "/mnt/My Disk",
                                                     "/var/lib/incus/storage-pools/default"])  # not the read-only archive
        self.assertIn(("/mnt/pool", "disk1:disk2", "fuse.mergerfs"), mounts)

    def test_macos_lists_the_data_volume_and_writable_local_volumes(self):
        self.assertEqual(read_node.mac_mounts(MAC_MOUNT), [("/System/Volumes/Data", "/dev/disk3s5", "apfs"), ("/Volumes/Backup", "/dev/disk5s1", "apfs")])

    def test_each_file_system_is_read_once_the_main_one_first(self):
        numbers = {"/": (100, 60), "/export/data": (1000, 30), "/srv/dev-disk-by-uuid-5f2a": (1000, 30), "/mnt/pool": (500, 10), "/empty": (0, 0)}
        mounts = [("/srv/dev-disk-by-uuid-5f2a", "/dev/sda1", "ext4"), ("/export/data", "/dev/sda1", "ext4"), ("/", "/dev/sda2", "ext4"),
                  ("/mnt/pool", "a:b", "fuse.mergerfs"), ("/empty", "x", "ext4"), ("/gone", "y", "ext4")]
        with patch.object(read_node.os, "statvfs", fake_statvfs(numbers)):
            found = read_node.disks(mounts)
        self.assertEqual([d["mnt_point"] for d in found], ["/", "/mnt/pool", "/export/data"])  # the bind mount, an empty and a gone one left out
        self.assertEqual(found[1], {"mnt_point": "/mnt/pool", "used": 490 * 1024, "size": 500 * 1024, "percent": 98.0,
                                    "device_name": "a:b", "fs_type": "fuse.mergerfs"})

    def test_without_a_mount_list_root_and_the_data_volume_are_read_as_before(self):
        with patch.object(read_node.os, "statvfs", fake_statvfs({"/": (100, 60), "/volume1": (100, 3)})), \
                patch.object(read_node.os.path, "ismount", lambda path: path == "/volume1"):
            self.assertEqual([d["mnt_point"] for d in read_node.disks()], ["/", "/volume1"])

    def test_linux_keeps_a_root_of_another_type(self):
        asked = []
        with tempfile.TemporaryDirectory() as temp, patch.object(read_node, "disks", lambda mounts: asked.append(mounts) or []):
            proc = Path(temp)
            (proc / "self").mkdir()
            (proc / "self/mounts").write_text("overlay / overlay ro 0 0\n/dev/sda1 /data ext4 rw 0 0\n")
            read_node.linux_disks(proc)
            read_node.linux_disks(proc / "missing")
        self.assertEqual(asked, [[("/data", "/dev/sda1", "ext4"), ("/", "", "")], []])  # no list: disks() reads "/" and the data volume

    def test_linux_keeps_a_read_only_root(self):
        self.assertEqual(read_node.linux_mounts("/dev/sda2 / ext4 ro,relatime 0 0\n/dev/sdb1 /iso ext4 ro 0 0\n"), [("/", "/dev/sda2", "ext4")])

    def test_one_file_system_is_read_once_while_it_is_written_to(self):
        calls = {"n": 0}

        def statvfs(path):  # free space moves between the readings of a bind mount and its source
            calls["n"] += 1
            return types.SimpleNamespace(f_blocks=1000, f_bfree=500 - calls["n"], f_bavail=500 - calls["n"], f_files=100,
                                         f_ffree=50 - calls["n"], f_frsize=1024)
        mounts = [("/srv/data", "/dev/sda1", "ext4"), ("/export/data", "/dev/sda1", "ext4"),
                  ("/mnt/pool", "mergerfs", "fuse.mergerfs"), ("/srv/pool", "mergerfs", "fuse.mergerfs")]
        with patch.object(read_node.os, "statvfs", statvfs):
            self.assertEqual([d["mnt_point"] for d in read_node.disks(mounts)], ["/mnt/pool", "/srv/data"])
        sizes = {"/mnt/pool": (1000, 10), "/mnt/media": (3000, 10)}  # two mergerfs pools that share a name
        with patch.object(read_node.os, "statvfs", fake_statvfs(sizes)):
            self.assertEqual(len(read_node.disks([("/mnt/pool", "mergerfs", "fuse.mergerfs"), ("/mnt/media", "mergerfs", "fuse.mergerfs")])), 2)

    def test_a_zfs_pool_is_read_with_its_snapshots(self):
        found = [{"mnt_point": "/", "used": 1, "size": 4, "percent": 25.0, "device_name": "/dev/sda1", "fs_type": "ext4"},
                 {"mnt_point": "/mnt/tank", "used": 2, "size": 100, "percent": 2.0, "device_name": "tank", "fs_type": "zfs"},
                 {"mnt_point": "/mnt/tank/media", "used": 40, "size": 138, "percent": 29.0, "device_name": "tank/media", "fs_type": "zfs"},
                 {"mnt_point": "/mnt/fast", "used": 5, "size": 10, "percent": 50.0, "device_name": "fast", "fs_type": "zfs"}]
        listing = "tank\t90\t10\nbad line\n"  # 40 of data, 48 of snapshots, 2 elsewhere; "fast" is not listed
        merged = read_node.with_zfs_pools(found, read_node.zfs_pools(listing))
        self.assertEqual([(d["mnt_point"], d["device_name"], d["used"], d["size"], d["percent"]) for d in merged],
                         [("/", "/dev/sda1", 1, 4, 25.0), ("/mnt/tank", "tank", 90, 100, 90.0), ("/mnt/fast", "fast", 5, 10, 50.0)])
        hub = filesystems(merged)
        self.assertEqual([(d["mount"], d["percent"]) for d in hub], [("/", 25.0), ("/mnt/fast", 50.0), ("/mnt/tank", 90.0)])
        with tempfile.TemporaryDirectory() as temp, patch.object(read_node, "disks", lambda mounts: found):
            (Path(temp) / "self").mkdir()
            (Path(temp) / "self/mounts").write_text("tank /mnt/tank zfs rw 0 0\n")
            self.assertEqual(read_node.linux_disks(Path(temp), zfs_list=lambda: listing)[1]["percent"], 90.0)
            self.assertEqual(read_node.linux_disks(Path(temp), zfs_list=lambda: ""), found)  # no zfs command: as read

    def test_glances_reports_zfs_and_pooled_file_systems(self):
        conf = prepare_node.glances_conf()
        self.assertIn("[fs]\nallow=zfs,fuse.mergerfs,fuse.shfs\n\n", conf)
        self.assertIn("[amp_services]", conf)


def fs(mount, used, size, device="", kind="", percent=None):
    entry = {"mnt_point": mount, "used": used, "size": size, "device_name": device, "fs_type": kind}
    if percent is not None:
        entry["percent"] = percent
    return entry


def options(mount, used, size, device, kind, opts, percent=None):
    return {**fs(mount, used, size, device, kind, percent), "options": opts}


GB = 2**30
# ms1's partitions as Glances 4.5.9 lists them (psutil 7.2.2), plus a mounted installer and an iOS simulator runtime.
MS1_FS = [
    options("/", 11 * GB, 926 * GB, "/dev/disk3s1s1", "apfs", "ro,local,rootfs,dovolfs,journaled,multilabel", 9.1),
    options("/System/Volumes/VM", 14 * GB, 926 * GB, "/dev/disk3s6", "apfs", "rw,noexec,local,dovolfs,dontbrowse,journaled,multilabel,noatime", 1.5),
    options("/System/Volumes/Preboot", 7 * GB, 926 * GB, "/dev/disk3s2", "apfs", "rw,local,dovolfs,dontbrowse,journaled,multilabel", 6.9),
    options("/System/Volumes/Update", 1 * GB, 926 * GB, "/dev/disk3s4", "apfs", "rw,local,dovolfs,dontbrowse,journaled,multilabel", 0.1),
    options("/System/Volumes/xarts", 0.1 * GB, 0.5 * GB, "/dev/disk1s2", "apfs", "rw,noexec,local,dovolfs,dontbrowse,journaled,multilabel,noatime", 1.1),
    options("/System/Volumes/iSCPreboot", 0.1 * GB, 0.5 * GB, "/dev/disk1s1", "apfs", "rw,local,dovolfs,dontbrowse,journaled,multilabel", 1.1),
    options("/System/Volumes/Hardware", 0.01 * GB, 0.5 * GB, "/dev/disk1s3", "apfs", "rw,local,dovolfs,dontbrowse,journaled,multilabel", 0.1),
    options("/System/Volumes/Data", 650 * GB, 926 * GB, "/dev/disk3s5", "apfs", "rw,local,dovolfs,dontbrowse,journaled,multilabel", 70.6),
    options("/Volumes/Recovery", 1.3 * GB, 926 * GB, "/dev/disk3s3", "apfs", "rw,local,dovolfs,dontbrowse,journaled,multilabel", 1.4),
    options("/Volumes/Keep Awake", 0.1 * GB, 1.2 * GB, "/dev/disk5s1", "apfs", "ro,nosuid,local,dovolfs,ignore-ownership,journaled,quarantine,multilabel", 7.8),
    options("/Volumes/Firefox", 0.3 * GB, 0.3 * GB, "/dev/disk6s1", "hfs", "ro,nosuid,local,ignore-ownership,quarantine", 99.0),
    options("/Library/Developer/CoreSimulator/Volumes/iOS_23A343", 17 * GB, 17.3 * GB, "/dev/disk7s1", "apfs",
            "ro,nosuid,local,dovolfs,dontbrowse,journaled,multilabel", 98.0),
]


class HubTests(unittest.TestCase):
    def test_a_mac_read_by_glances_has_one_disk_and_no_alert(self):
        node = {"id": "ms1", "name": "ms1", "status": "online", **sanitize_glances({"fs": MS1_FS}, NOW)}
        self.assertEqual([(d["mount"], d["percent"]) for d in node["disks"]], [("/System/Volumes/Data", 70.6)])
        self.assertEqual((node["metrics"]["diskMount"], node["metrics"]["diskPercent"]), ("/System/Volumes/Data", 70.6))
        self.assertEqual(alerts.conditions(dict(alerts.DEFAULT_RULES), [node], {}, [], NOW), {})
        backup = options("/Volumes/Backup", 95, 100, "/dev/disk8s1", "apfs", "rw,local,nodev,nosuid,journaled", 95)
        node = {"id": "ms1", "name": "ms1", "status": "online", **sanitize_glances({"fs": MS1_FS + [backup]}, NOW)}
        self.assertEqual([d["mount"] for d in node["disks"]], ["/System/Volumes/Data", "/Volumes/Backup"])
        self.assertEqual(set(alerts.conditions(dict(alerts.DEFAULT_RULES), [node], {}, [], NOW)), {"node:ms1:disk:/Volumes/Backup"})

    def test_a_read_only_root_is_only_a_fallback_and_does_not_alert(self):
        found = filesystems([options("/", 99, 100, "/dev/mmcblk0p2", "ext4", "ro,relatime", 99), options("/mnt/data", 50, 100, "/dev/sda1", "ext4", "rw", 50),
                             options("/mnt/image", 100, 100, "/dev/loop0", "ext4", "ro", 100)])
        self.assertEqual([(d["mount"], d.get("readOnly")) for d in found], [("/", True), ("/mnt/data", None)])
        node = {"id": "pi", "name": "pi", "status": "online", "metrics": {"diskMount": "/", "diskPercent": 99}, "disks": found}
        self.assertEqual(alerts.conditions(dict(alerts.DEFAULT_RULES), [node], {}, [], NOW), {})
        self.assertEqual(filesystems([fs("/", 10, 100, "/dev/sda1", "ext4", 10)])[0].get("readOnly"), None)  # no options: as before

    def test_an_incus_storage_pool_is_watched_but_not_its_containers(self):
        found = filesystems([fs("/", 10, 100, "/dev/nvme0n1p2", "ext4", 10),
                             fs("/var/lib/incus/storage-pools/default", 95, 100, "/dev/loop20", "btrfs", 95),
                             fs("/var/lib/incus/storage-pools/default/containers/web", 95, 100, "/dev/loop21", "btrfs", 95),
                             fs("/var/snap/lxd/common/lxd/storage-pools/zpool", 1, 100, "/dev/loop22", "btrfs", 1),
                             fs("/var/lib/incus/devices/web/disk.data", 9, 10, "/dev/sdb1", "ext4", 90)])
        self.assertEqual([d["mount"] for d in found], ["/", "/var/lib/incus/storage-pools/default", "/var/snap/lxd/common/lxd/storage-pools/zpool"])

    def test_a_pool_bound_twice_is_one_disk_while_it_is_written_to(self):
        found = filesystems([fs("/", 1, 4, "/dev/sda1", "ext4"), fs("/mnt/pool", 50, 200, "mergerfs", "fuse.mergerfs"),
                             fs("/srv/pool", 51, 200, "mergerfs", "fuse.mergerfs"), fs("/mnt/media", 50, 300, "mergerfs", "fuse.mergerfs")])
        self.assertEqual([d["mount"] for d in found], ["/", "/mnt/pool", "/mnt/media"])

    def test_every_data_file_system_once_the_main_disk_first(self):
        found = filesystems([
            fs("/home", 30, 100, "/dev/sda2", "btrfs", 30), fs("/", 30, 100, "/dev/sda2", "btrfs", 30),  # one btrfs, two subvolumes
            fs("/mnt/disk2", 97, 100, "/dev/sdc1", "xfs", 97), fs("/dev/shm", 1, 10, "tmpfs", "tmpfs"),
            fs("/var/lib/docker/overlay2/x/merged", 1, 10, "overlay", "overlay"), fs("/snap/core/1", 10, 10, "/dev/loop1", "squashfs"),
            fs("/mnt/zero", 0, 0, "/dev/sdx", "ext4"), fs("/mnt/pool", 50, 200, "mergerfs", "fuse.mergerfs"),
            fs("/srv/pool", 50, 200, "mergerfs", "fuse.mergerfs"),  # the same pool bound again
        ])
        self.assertEqual([(d["mount"], d["percent"]) for d in found], [("/", 30), ("/mnt/pool", 25.0), ("/mnt/disk2", 97)])
        self.assertEqual(found[0], {"mount": "/", "device": "/dev/sda2", "fsType": "btrfs", "usedBytes": 30, "totalBytes": 100, "percent": 30})

    def test_a_zfs_pool_is_one_disk(self):
        found = filesystems([fs("/mnt/tank/media", 8.6 * TB, 10.2 * TB, "tank/media", "zfs", 84), fs("/mnt/tank", 0.2 * TB, 1.8 * TB, "tank", "zfs", 11),
                             fs("/mnt/tank/backup", 0.1 * TB, 1.7 * TB, "tank/backup", "zfs", 6), fs("/", 1, 4, "/dev/sda1", "ext4", 25)])
        self.assertEqual([d["mount"] for d in found], ["/", "/mnt/tank"])
        self.assertEqual((found[1]["device"], found[1]["percent"]), ("tank", round(8.9 * 100 / 10.5, 1)))

    def test_the_data_volume_is_the_main_disk(self):
        found = filesystems([fs("/", 10, 100), fs("/mnt/user", 95, 100, "shfs", "fuse.shfs", 95), fs("/mnt/cache", 50, 100, "/dev/nvme0n1p1", "btrfs")])
        self.assertEqual(main_disk(found)["mount"], "/mnt/user")
        self.assertEqual(found[0]["mount"], "/mnt/user")

    def test_the_list_keeps_the_fullest_when_there_are_too_many(self):
        found = filesystems([fs("/", 1, 100, "/dev/sda1")] + [fs(f"/mnt/d{i:02}", i, 100, f"/dev/sd{i}") for i in range(1, 41)])
        self.assertEqual(len(found), 32)
        self.assertEqual(found[0]["mount"], "/")
        self.assertNotIn("/mnt/d01", [d["mount"] for d in found])
        self.assertIn("/mnt/d40", [d["mount"] for d in found])

    def test_the_kept_set_does_not_change_with_small_movements(self):
        def kept(wobble):
            entries = [fs("/", 1, 1000, "/dev/sda1")] + [fs(f"/mnt/d{i:02}", 500 + (wobble if i % 2 else 0), 1000, f"/dev/sd{i}") for i in range(40)]
            return [d["mount"] for d in filesystems(entries)]
        self.assertEqual(kept(0), kept(3))  # 50.0% and 50.3%: the same whole percent, so the same mounts by name
        self.assertEqual(kept(0)[1:3], ["/mnt/d00", "/mnt/d01"])

    def test_the_overview_keeps_the_main_disk_metrics_and_the_list(self):
        raw = {"fs": [fs("/", 8, 100, "/dev/sda1", "ext4", 8), fs("/mnt/tank", 97, 100, "tank", "zfs", 97)]}
        node = sanitize_glances(raw, NOW)
        self.assertEqual((node["metrics"]["diskPercent"], node["metrics"]["diskMount"], node["metrics"]["diskTotalBytes"]), (8, "/", 100))
        self.assertEqual([(d["mount"], d["percent"]) for d in node["disks"]], [("/", 8), ("/mnt/tank", 97.0)])
        self.assertEqual(sanitize_glances({}, NOW)["disks"], [])


class AlertTests(unittest.TestCase):
    def node(self, **extra):
        return {"id": "nas", "name": "nas", "status": "online", "metrics": {"diskPercent": 8, "diskMount": "/"}, "services": [], **extra}

    def test_each_full_file_system_alerts_on_its_own(self):
        disks = [{"mount": "/", "percent": 8}, {"mount": "/mnt/tank", "percent": 97}, {"mount": "/mnt/disk2", "percent": 91.6}]
        found = alerts.conditions(dict(alerts.DEFAULT_RULES), [self.node(disks=disks)], {}, [], NOW)
        self.assertEqual(set(found), {"node:nas:disk:/mnt/tank", "node:nas:disk:/mnt/disk2"})
        self.assertEqual(found["node:nas:disk:/mnt/tank"]["text"], "Disk /mnt/tank on nas is 97% full")
        self.assertEqual((found["node:nas:disk:/mnt/disk2"]["severity"], found["node:nas:disk:/mnt/disk2"]["hold"]), ("problem", alerts.RESOURCE_HOLD_SECONDS))
        self.assertEqual(alerts.conditions({**alerts.DEFAULT_RULES, "disk_percent": None}, [self.node(disks=disks)], {}, [], NOW), {})
        found = alerts.conditions({**alerts.DEFAULT_RULES, "disk_percent": 5}, [self.node(disks=disks)], {}, [], NOW)
        self.assertEqual(set(found), {"node:nas:disk", "node:nas:disk:/mnt/tank", "node:nas:disk:/mnt/disk2"})  # the main disk keeps its key
        self.assertEqual(found["node:nas:disk"]["text"], "Disk / on nas is 8% full")
        one = alerts.conditions({**alerts.DEFAULT_RULES, "disk_percent": 5}, [self.node(disks=disks[:1])], {}, [], NOW)
        self.assertEqual(one["node:nas:disk"]["text"], "Disk on nas is 8% full")

    def test_a_node_without_a_list_alerts_on_its_main_disk(self):
        found = alerts.conditions(dict(alerts.DEFAULT_RULES), [self.node(metrics={"diskPercent": 95})], {}, [], NOW)
        self.assertEqual(found["node:nas:disk"]["text"], "Disk on nas is 95% full")

    def test_a_full_disk_stays_firing_through_the_upgrade(self):
        with tempfile.TemporaryDirectory() as temp:
            store = AlertStore(TrackerStore(temp, lambda: NOW, node_ids={"ms1"}))
            rules = dict(alerts.DEFAULT_RULES)
            old = {"id": "ms1", "name": "ms1", "status": "online", "metrics": {"diskPercent": 94, "diskMount": "/System/Volumes/Data"}}
            new = {**old, "disks": [{"mount": "/System/Volumes/Data", "percent": 94}, {"mount": "/Volumes/Backup", "percent": 20}]}
            events = []
            for step, node in enumerate([old, old, old, new, new, {**new, "disks": []}, new]):  # an older hub, then this one
                at = NOW + step * 60
                events += store.evaluate(alerts.conditions(rules, [node], {}, [], at), at, held=alerts.unknown([node]))
            self.assertEqual([(e["status"], e["key"]) for e in events], [("firing", "node:ms1:disk")])
            self.assertEqual(store.listing()["firing"][0]["text"], "Disk /System/Volumes/Data on ms1 is 94% full")

    def test_an_unreachable_node_keeps_its_disk_alerts(self):
        prefixes, keep = alerts.unknown([{"id": "nas", "status": "offline"}])
        self.assertTrue(alerts._held("node:nas:disk:/mnt/tank", (prefixes, keep)))


if __name__ == "__main__":
    unittest.main()
