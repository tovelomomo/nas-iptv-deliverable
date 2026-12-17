import shutil,subprocess,unittest
from unittest.mock import patch
from iptv.core import probe

@unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('openssl'),'requires ffmpeg and openssl')
class MediaProbeTests(unittest.TestCase):
    def clip(self):
        result=subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','testsrc2=size=64x64:rate=10',
            '-t','1','-c:v','libx264','-movflags','frag_keyframe+empty_moov','-f','mp4','pipe:1'],capture_output=True,check=True)
        return result.stdout
    def test_aes128_hls_is_decrypted_and_decoded(self):
        key=bytes.fromhex('00112233445566778899aabbccddeeff');iv=(7).to_bytes(16,'big')
        encrypted=subprocess.run(['openssl','enc','-aes-128-cbc','-K',key.hex(),'-iv',iv.hex()],input=self.clip(),capture_output=True,check=True).stdout
        data={'https://media.test/live.m3u8':b'#EXTM3U\n#EXT-X-MEDIA-SEQUENCE:7\n#EXT-X-KEY:METHOD=AES-128,URI="key.bin"\n#EXTINF:1,\nsegment.ts\n#EXT-X-ENDLIST',
              'https://media.test/key.bin':key,'https://media.test/segment.ts':encrypted}
        with patch('iptv.core.fetch',side_effect=lambda url,**kwargs:(url,data[url])):
            elapsed,_=probe('https://media.test/live.m3u8',decode=True)
        self.assertGreaterEqual(elapsed,0)
    def test_http_media_header_alone_does_not_pass(self):
        with patch('iptv.core.fetch',return_value=('https://media.test/x.mp4',b'0000ftyp'+b'\x00'*1000)):
            with self.assertRaisesRegex(ValueError,'解码失败'):
                probe('https://media.test/x.mp4',decode=True)
if __name__=='__main__':unittest.main()
