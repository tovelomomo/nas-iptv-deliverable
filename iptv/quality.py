import json
import subprocess


def media_quality(body):
    """Inspect the already downloaded, decrypted media; never let ffprobe fetch URLs."""
    try:
        result = subprocess.run(['ffprobe', '-v', 'error', '-threads', '1', '-protocol_whitelist', 'pipe',
                                 '-select_streams', 'v:0', '-show_entries',
                                 'stream=width,height,avg_frame_rate,r_frame_rate,bit_rate,codec_name',
                                 '-of', 'json', 'pipe:0'], input=body, capture_output=True, timeout=4)
        stream = json.loads(result.stdout).get('streams', [{}])[0]
        rate = stream.get('avg_frame_rate')
        if not rate or rate == '0/0':
            rate = stream.get('r_frame_rate') or '0/1'
        numerator, _, denominator = rate.partition('/')
        fps = float(numerator) / (float(denominator or 1) or 1)
        return {'width': int(stream.get('width', 0)), 'height': int(stream.get('height', 0)),
                'fps': round(fps, 2), 'codec': stream.get('codec_name', ''),
                'video_mbps': round(float(stream.get('bit_rate') or 0) / 1_000_000, 3)}
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return {}


def quality_key(line, sports=False):
    mbps = line.get('mbps', 0)
    required = max(line.get('required_mbps', 0), line.get('video_mbps', 0), 1)
    latency = line.get('latency', 99)
    unstable = bool(mbps and mbps < required * 1.5) or latency > 8
    height = min(int(line.get('height', 0)), 2160)
    codec = str(line.get('codec') or '').casefold()
    fps = float(line.get('fps') or 0)
    # 4K/HEVC/50fps can freeze with audio intact on TV boxes whose hardware
    # decoder cannot sustain the stream. Prefer stable 1080p H.264 first.
    decode_risk = (height >= 2160 or (codec == 'hevc' and height >= 1080)
                   or (fps >= 50 and height >= 2160))
    motion = int(fps >= 45 and height >= 720) if sports else 0
    return (line.get('failures', 0), unstable, decode_risk, -motion, -height,
            -min(fps, 60), latency + 8 / max(mbps, 1))
