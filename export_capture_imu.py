"""Export a same-frame HE-009 IMU packet for the existing HE-006 replay tool.

No calibration, synchronization error bound or ground-contact label is inferred.
"""
import argparse
import json
from pathlib import Path
from physical_capture import validate_session,safe_path


def packet_for(root,sample_id):
    session=validate_session(root);sample=next(s for s in session['samples'] if s['sample_id']==sample_id)
    if sample['status']!='COMPLETE':raise ValueError('Incomplete capture')
    artifact=next(a for a in sample['artifacts'] if a['role']=='evidence')
    evidence=json.loads(safe_path(root,artifact['path']).read_text());packet=dict(evidence['imu'])
    packet.update(session_id=session['session_id'],frame_id=sample['frame_id'],width=evidence['image']['size'][0],height=evidence['image']['size'][1],
        source_evidence_sha256=artifact['sha256'],data_kind='NATIVE_SENSOR_CAPTURE_UNVALIDATED' if session['data_kind']!='SYNTHETIC_CAPTURE' else 'SYNTHETIC_CAPTURE',
        camera=packet.get('camera',evidence.get('camera',{})),health_arrival_s=evidence['health_monotonic_s'],ground_contacts=[])
    if 'camera_host_s' in evidence:packet['camera_host_s']=evidence['camera_host_s'];packet['camera_source_s']=evidence['camera_timestamp_s']
    elif 'camera_source_ns' in evidence:packet['camera_source_ns']=evidence['camera_source_ns']
    else:packet.update(camera_source_s=evidence['camera_timestamp_s'],camera_timebase='UNKNOWN',clock_verified=False)
    return packet


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--session',type=Path,required=True);p.add_argument('--sample',required=True);p.add_argument('--output',type=Path,required=True);a=p.parse_args()
    data=json.dumps(packet_for(a.session,a.sample),indent=2,allow_nan=False)
    with a.output.open('x') as f:f.write(data+'\n')
    print('UNVERIFIED packet exported; geometry bounds/ground contacts not invented')


if __name__=='__main__':main()
