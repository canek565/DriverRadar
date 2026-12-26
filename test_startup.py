"""Run with a desktop session. All network and update operations are mocked."""
import os
import unittest
from unittest.mock import patch
import DriverRadar as d

@unittest.skipUnless(os.getenv('DISPLAY') or os.getenv('WAYLAND_DISPLAY'),'requires GTK display')
class Startup(unittest.TestCase):
    def wait_for(self,condition):
        loop=d.GLib.MainLoop()
        def poll():
            if condition():
                loop.quit()
                return False
            return True
        timer=d.GLib.timeout_add(3000,lambda: loop.quit())
        d.GLib.timeout_add(15,poll)
        loop.run()
        self.assertTrue(condition())
        d.GLib.source_remove(timer)

    @classmethod
    def setUpClass(cls):
        cls.app=d.Gtk.Application()
        cls.app.register(None)

    def launch(self,tag):
        for name,result in [('scan',([],[],{},{})),('newest',tag),('download_program',b'test'),('replace_program',None)]:
            mock=patch.object(d,name,return_value=result)
            setattr(self,name,mock.start())
            self.addCleanup(mock.stop)
        radar=d.Radar(self.app)
        self.addCleanup(radar.win.destroy)
        self.wait_for(lambda: radar.check_app.get_sensitive() and radar.go.get_sensitive())
        self.newest.assert_called_once_with()
        self.download_program.assert_not_called()
        self.replace_program.assert_not_called()
        return radar

    def test_current(self):
        self.assertFalse(self.launch('v'+d.VERSION).offer.get_visible())

    def test_unavailable(self):
        self.assertFalse(self.launch(None).offer.get_visible())

    def test_later(self):
        radar=self.launch('v99.0.0')
        self.assertTrue(radar.offer.get_visible())
        radar.later.emit('clicked')
        self.assertFalse(radar.offer.get_visible())
        self.assertTrue(radar.apply_app.get_visible())
        self.download_program.assert_not_called()

    @patch.object(d.os,'execv')
    def test_accept(self,restart):
        radar=self.launch('v99.0.0')
        radar.accept.emit('clicked')
        self.wait_for(lambda: restart.called)
        self.download_program.assert_called_once_with('v99.0.0')
        self.replace_program.assert_called_once()
        restart.assert_called_once_with(d.sys.executable,[d.sys.executable,str(d.Path(d.__file__).resolve())])
        self.assertIsNone(radar.next_tag)

    @patch.object(d.os,'execv')
    def test_failed_update(self,restart):
        radar=self.launch('v99.0.0')
        self.replace_program.side_effect=OSError('read only')
        radar.accept.emit('clicked')
        self.wait_for(lambda: not radar.upgrading)
        restart.assert_not_called()
        self.assertTrue(radar.accept.get_visible())

    @patch.object(d.os,'execv',side_effect=OSError('restart failed'))
    def test_wait_and_recover(self,restart):
        radar=self.launch('v99.0.0')
        radar.scanning=True
        radar.accept.emit('clicked')
        self.wait_for(lambda: radar.restart_tag is not None)
        restart.assert_not_called()
        radar.show([],[],{},{})
        self.wait_for(lambda: not radar.upgrading)
        restart.assert_called_once()
        self.assertTrue(radar.go.get_sensitive())
        self.assertIn('вручную',radar.offer_text.get_text())
