import unittest
from unittest.mock import patch
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import DriverRadar as app

def luminance(value):
    channels=[int(value[i:i+2],16)/255 for i in (0,2,4)]
    r,g,b=[v/12.92 if v<=0.04045 else ((v+0.055)/1.055)**2.4 for v in channels]
    return 0.2126*r+0.7152*g+0.0722*b

class Appearance(unittest.TestCase):
    def test_contrast(self):
        for name,palette in app.THEMES.items():
            values=list(map(luminance,palette.split()))
            for text,background in [(4,0),(4,1),(4,2),(4,3),(4,8),(5,0),(5,1),(5,2),
                                    (5,8),(6,1),(6,2),(6,8),(7,6),(9,0),(9,10)]:
                low,high=sorted((values[text],values[background]))
                with self.subTest(theme=name,pair=(text,background)):
                    self.assertGreaterEqual((high+.05)/(low+.05),4.5)

    def test_restore(self):
        with TemporaryDirectory() as tmp,patch.object(app,'CONFIG',Path(tmp)/'prefs.json'):
            for i,name in enumerate(app.THEMES):
                app.CONFIG.write_text(json.dumps(dict(theme=name,motion=False)))
                self.assertEqual(app.preferences(),(i,False))
