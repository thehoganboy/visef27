"""Offline camera/IMU replay. No desktop IMU is assumed or synthesized here."""
import argparse
import json
import math
from pathlib import Path
import numpy as np
from imu_geometry import IMUSample,IMUBuffer,rotation,ground_depth,map_pixel,intrinsics,unit_quaternion


def replay(packet,calibration=None):
    calibration=calibration or {}
    buffer=IMUBuffer(sample_interval_s=calibration.get('sample_interval_s',.02),freshness_intervals=calibration.get('freshness_intervals',3)); lease=buffer.start()
    samples=packet.get('imu_samples',[])
    override=calibration.get('measured_timestamp_bound_s')
    for row in samples:
        uncertainty=row.get('timestamp_uncertainty_s')
        if uncertainty is None and override is not None: uncertainty=override
        sample=IMUSample(row['timestamp_s'],tuple(row['quaternion_wxyz']),tuple(row['gravity_down_m_s2']),
            tuple(row['angular_velocity_rad_s']) if row.get('angular_velocity_rad_s') is not None else None,
            tuple(row['linear_acceleration_m_s2']) if row.get('linear_acceleration_m_s2') is not None else None,
            row['source'],row['timebase'],row['quality'],uncertainty)
        buffer.append(sample,lease)
    native=packet.get('data_kind')=='NATIVE_SENSOR_CAPTURE_UNVALIDATED'
    if native:
        if 'camera_host_s' in packet:
            timestamp=packet['camera_host_s']; timebase='APPLE_HOST_TIME'; verified=timestamp is not None
        else:
            timestamp=packet.get('camera_source_ns',0)/1e9; timebase='ANDROID_ELAPSED_REALTIME'
            verified=packet.get('camera',{}).get('timestamp_source')=='API_REALTIME_DECLARED'
    else:
        timestamp=packet.get('camera_source_s'); timebase=packet.get('camera_timebase','UNKNOWN'); verified=packet.get('clock_verified',False)
    # A bound needs an explicit physical/simulator provenance; never infer it
    # from endpoint separation or discrete gyro readings.
    omega=calibration.get('angular_rate_bound_rad_s') if calibration.get('angular_rate_bound_basis') else None
    valid_rate=isinstance(omega,(int,float)) and not isinstance(omega,bool) and math.isfinite(omega) and omega>=0
    rate_status='DECLARED_ASSUMPTION' if valid_rate else 'MISSING_OR_INVALID'
    snapshot=buffer.capture(timestamp,timebase,verified,calibration.get('camera_timing_bound_s'),omega if valid_rate else None)
    aligned=snapshot['alignment']
    # Necessary endpoint consistency condition, allowing the separately declared
    # endpoint orientation and sample-clock errors. Passing is not proof of an
    # intersample physical speed limit (an out-and-back excursion is invisible).
    if valid_rate:
        try:
            epsilon=float(calibration['bounds'][7])
            if not math.isfinite(epsilon) or epsilon<0: raise ValueError('ORIENTATION_BOUND')
            snapshot_samples=snapshot['samples']
            for a,b in zip(snapshot_samples,snapshot_samples[1:]):
                if a.timestamp_uncertainty_s is None or b.timestamp_uncertainty_s is None: continue
                theta=2*math.acos(min(1.,abs(float(unit_quaternion(a.quaternion)@unit_quaternion(b.quaternion)))))
                allowed=2*epsilon+omega*(b.timestamp-a.timestamp+a.timestamp_uncertainty_s+b.timestamp_uncertainty_s)
                if theta>allowed+1e-10:
                    valid_rate=False; rate_status='CONTRADICTED_BY_ENDPOINTS'; break
        except (KeyError,TypeError,ValueError,IndexError):
            valid_rate=False; rate_status='INVALID_ORIENTATION_BUDGET'
    if not valid_rate: aligned['interpolation_bound_rad']=None
    capture_consistent=True
    if native:
        capture_consistent=(isinstance(packet.get('generation'),int) and packet['generation']>=0 and
            all(s.get('generation')==packet['generation'] for s in samples) and packet.get('capture_consistency')=='ATOMIC_IMU_EPOCH' and
            packet.get('generation')==packet.get('imu_generation')==packet.get('sample_generation'))
        if not capture_consistent: aligned=dict(status='EPOCH_UNVERIFIED',quaternion=None,generation=snapshot['generation'])
    rows=[]; rwc=None
    try:
        if aligned.get('quaternion') is not None and calibration.get('camera_to_device_wxyz') is not None:
            rwc=rotation(aligned['quaternion'])@rotation(calibration['camera_to_device_wxyz'])
    except ValueError: pass
    for point in packet.get('ground_contacts',calibration.get('ground_contacts',[])):
        request=dict(pixel=point['pixel'],height=calibration.get('height_m'),k=calibration.get('k'),
            gravity=(rwc.T@np.array([0,0,-1])).tolist() if rwc is not None else None,
            contact=point.get('verified_ground_contact',False),calibrated=calibration.get('intrinsics_verified',False),
            transform_valid=calibration.get('transform_verified',False) and calibration.get('pixel_transform_verified',False),
            rectified=calibration.get('rectified',False),imu_valid=calibration.get('imu_validated',False),sync=aligned['status'],bounds=calibration.get('bounds'))
        if packet.get('width') and packet.get('height') and not (0<=point['pixel'][0]<packet['width'] and 0<=point['pixel'][1]<packet['height']):
            request['contact']=False
        try:
            request['pixel']=map_pixel(np.asarray(calibration['image_to_calibrated']),point['pixel']).tolist()
            bounds=list(request['bounds'])
            if not valid_rate or aligned.get('interpolation_bound_rad') is None:
                request['imu_valid']=False
            else:
                # e[7]: endpoint/extrinsic orientation only. e[8]: clock only.
                # HELD age and path deviation occur exactly once in motion budget.
                bounds[7]+=aligned['interpolation_bound_rad']
                bounds[8]=max(bounds[8],aligned.get('timing_bound_s') or 0)
                bounds[9]=omega
            request['bounds']=bounds
        except (KeyError,ValueError,TypeError): request['transform_valid']=False
        result=ground_depth(request)
        rows.append(dict(label=point.get('label'),result=result,reference_optical_m=point.get('reference_optical_m'),
            reference_ray_m=point.get('reference_ray_m'),reference_horizontal_m=point.get('reference_horizontal_m')))
    times=[row['timestamp_s'] for row in samples]
    intervals=np.diff(times); positive=intervals[intervals>0]
    return dict(schema=1,data_kind='REPLAY_'+packet.get('data_kind','UNKNOWN'),alignment=aligned,points=rows,
        observed_hz=float(1/np.median(positive)) if len(positive) else None,imu_sample_count=len(samples),
        geometry_coverage=sum(r['result']['status']=='VALID_RESEARCH' for r in rows)/len(rows) if rows else 0,
        calibration_status='UNVERIFIED',capture_consistent=capture_consistent,
        angular_rate_bound_rad_s=omega if valid_rate else None,angular_rate_bound_basis=calibration.get('angular_rate_bound_basis'),
        angular_rate_bound_status=rate_status,
        uncertainty_origin='endpoint orientation + clock*rate + separate interpolation/hold bound; missing bounds remain unknown',
        note='No velocity integration, SAFE decision or production audio publication')


def main():
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('--capture',type=Path,required=True)
    p.add_argument('--calibration',type=Path); p.add_argument('--output',type=Path,required=True); a=p.parse_args()
    result=replay(json.loads(a.capture.read_text()),json.loads(a.calibration.read_text()) if a.calibration else None)
    a.output.write_text(json.dumps(result,indent=2,allow_nan=False)+'\n')


if __name__=='__main__': main()
