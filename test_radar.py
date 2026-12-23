import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock,patch
import DriverRadar as d

class TestRadar(unittest.TestCase):
    @patch.object(d,'urlopen')
    def test_upgrade(self,opener):
        from pathlib import Path
        import tempfile
        reply=opener.return_value.__enter__.return_value
        reply.geturl.return_value='https://raw.githubusercontent.com/canek565/DriverRadar/v99.0.0/DriverRadar.py'
        reply.read.return_value=b"VERSION='98.0.0'"
        with self.assertRaises(ValueError):
            d.download_program('v99.0.0')
        reply.read.return_value=b"VERSION='99.0.0'"
        with tempfile.TemporaryDirectory() as tmp:
            file=Path(tmp)/'DriverRadar.py'
            file.write_bytes(b'original')
            d.replace_program(file,d.download_program('v99.0.0'))
            self.assertEqual(file.read_bytes(),reply.read.return_value)
            self.assertEqual(file.with_suffix('.py.bak').read_bytes(),b'original')

    def test_versions(self):
        self.assertGreater(d.version_key('v1.0.0'),d.version_key('v1.0.0-beta.10'))
        self.assertGreater(d.version_key('v1.0.0-beta.10'),d.version_key('1.0.0-beta.2'))
        self.assertFalse(d.version_key('../other'))

    def test_names(self):
        self.assertEqual(d.normal('nvidia-driver-570:amd64'),'nvidia-utils')
        self.assertEqual(d.normal('intel-microcode:amd64'),'intel-ucode')
        self.assertEqual(d.normal('mesa-dri-drivers:x86_64'),'mesa')
        self.assertNotEqual(d.normal('linux-image-generic:amd64'),'mesa')

    @patch.object(d,'run')
    def test_kernel_blocked(self,run):
        run.return_value=NS(returncode=0,stdout='linux 6 https://example.org/linux-6.pkg.tar.zst\nnvidia 2 https://example.org/nvidia-2.pkg.tar.zst')
        self.assertFalse(d.plan('db',{'nvidia':'2'})[0])

    @patch.object(d,'run')
    def test_driver_only(self,run):
        run.return_value=NS(returncode=0,stdout='mesa 2 https://example.org/mesa-2.pkg.tar.zst')
        self.assertTrue(d.plan('db',{'mesa':'2'})[0])
        self.assertFalse(d.plan('db',{'mesa':'3'})[0])

    def test_simulation(self):
        pk=NS(TransactionFlagEnum=NS(ONLY_TRUSTED=1,SIMULATE=2),InfoEnum=NS(UPDATING=3))
        client=Mock()
        result=client.update_packages.return_value
        result.get_error_code.return_value=None
        pkg=Mock()
        pkg.get_name.return_value='mesa'
        pkg.get_arch.return_value='amd64'
        pkg.get_info.return_value=3
        pkg.get_id.return_value='mesa;2;amd64;repo'
        result.get_package_array.return_value=[pkg]
        ids={'mesa:amd64':pkg.get_id()}
        self.assertTrue(d.pk_plan(client,pk,ids))
        pkg.get_name.return_value='kernel'
        self.assertFalse(d.pk_plan(client,pk,ids))
        result.get_package_array.return_value=[]
        self.assertFalse(d.pk_plan(client,pk,ids))

if __name__=='__main__':
    unittest.main()
