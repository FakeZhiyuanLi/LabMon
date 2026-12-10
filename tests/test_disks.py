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
from tracker_backend import filesystems, main_disk, sanitize_glances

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
                                                     "/mnt/tank/media", "/mnt/pool", "/mnt/user", "/var/lib/docker", "/mnt/My Disk"])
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
        with tempfile.TemporaryDirectory() as temp, patch.object(read_node, "disks", lambda mounts: mounts):
            proc = Path(temp)
            (proc / "self").mkdir()
            (proc / "self/mounts").write_text("overlay / overlay rw 0 0\n/dev/sda1 /data ext4 rw 0 0\n")
            self.assertEqual(read_node.linux_disks(proc), [("/data", "/dev/sda1", "ext4"), ("/", "", "")])
            self.assertEqual(read_node.linux_disks(proc / "missing"), [])  # no list: disks() reads "/" and the data volume

    def test_glances_reports_zfs_and_pooled_file_systems(self):
        conf = prepare_node.glances_conf()
        self.assertIn("[fs]\nallow=zfs,fuse.mergerfs,fuse.shfs\n\n", conf)
        self.assertIn("[amp_services]", conf)


def fs(mount, used, size, device="", kind="", percent=None):
    entry = {"mnt_point": mount, "used": used, "size": size, "device_name": device, "fs_type": kind}
    if percent is not None:
        entry["percent"] = percent
    return entry


class HubTests(unittest.TestCase):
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

    def test_the_overview_keeps_the_main_disk_metrics_and_the_list(self):
        raw = {"fs": [fs("/", 8, 100, "/dev/sda1", "ext4", 8), fs("/mnt/tank", 97, 100, "tank", "zfs", 97)]}
        node = sanitize_glances(raw, NOW)
        self.assertEqual((node["metrics"]["diskPercent"], node["metrics"]["diskMount"], node["metrics"]["diskTotalBytes"]), (8, "/", 100))
        self.assertEqual([(d["mount"], d["percent"]) for d in node["disks"]], [("/", 8), ("/mnt/tank", 97.0)])
        self.assertEqual(sanitize_glances({}, NOW)["disks"], [])


class AlertTests(unittest.TestCase):
    def node(self, **extra):
        return {"id": "nas", "name": "nas", "status": "online", "metrics": {"diskPercent": 8}, "services": [], **extra}

    def test_each_full_file_system_alerts_on_its_own(self):
        disks = [{"mount": "/", "percent": 8}, {"mount": "/mnt/tank", "percent": 97}, {"mount": "/mnt/disk2", "percent": 91.6}]
        found = alerts.conditions(dict(alerts.DEFAULT_RULES), [self.node(disks=disks)], {}, [], NOW)
        self.assertEqual(set(found), {"node:nas:disk:/mnt/tank", "node:nas:disk:/mnt/disk2"})
        self.assertEqual(found["node:nas:disk:/mnt/tank"]["text"], "Disk /mnt/tank on nas is 97% full")
        self.assertEqual((found["node:nas:disk:/mnt/disk2"]["severity"], found["node:nas:disk:/mnt/disk2"]["hold"]), ("problem", alerts.RESOURCE_HOLD_SECONDS))
        self.assertEqual(alerts.conditions({**alerts.DEFAULT_RULES, "disk_percent": None}, [self.node(disks=disks)], {}, [], NOW), {})
        self.assertEqual(set(alerts.conditions({**alerts.DEFAULT_RULES, "disk_percent": 5}, [self.node(disks=disks)], {}, [], NOW)),
                         {"node:nas:disk:/", "node:nas:disk:/mnt/tank", "node:nas:disk:/mnt/disk2"})

    def test_a_node_without_a_list_alerts_on_its_main_disk(self):
        found = alerts.conditions(dict(alerts.DEFAULT_RULES), [self.node(metrics={"diskPercent": 95})], {}, [], NOW)
        self.assertEqual(found["node:nas:disk"]["text"], "Disk on nas is 95% full")

    def test_an_unreachable_node_keeps_its_disk_alerts(self):
        prefixes, keep = alerts.unknown([{"id": "nas", "status": "offline"}])
        self.assertTrue(alerts._held("node:nas:disk:/mnt/tank", (prefixes, keep)))


if __name__ == "__main__":
    unittest.main()
