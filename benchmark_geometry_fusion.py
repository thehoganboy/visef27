"""Compare geometry and unchanged M0 at the same Blender reference pixels.

All rows (including inapplicable, unavailable and fault-injection rows) remain in
coverage denominators. This does not assess an automatic ground-contact detector.
"""
import argparse
import copy
from collections import Counter
import json
from pathlib import Path
import time
import cv2
import numpy as np
from research_depth_models import ResearchAdapter
from replay_imu_geometry import replay
from imu_geometry import intrinsics,rotation
from model_integrity import sha256


def statistics(values):
    return dict(count=len(values),mae_m=float(np.mean(np.abs(values))) if values else None,
                rmse_m=float(np.sqrt(np.mean(np.square(values)))) if values else None,
                signed_bias_m=float(np.mean(values)) if values else None)


def case_directory(root,item):
    path=(root/item.get('case_id',item['scenario']+'-'+str(item['frame']))).resolve()
    if not path.is_relative_to(root.resolve()): raise ValueError('Out-of-root scenario path')
    return path


def simulated_motion_assumption(calibration,packet):
    # blender_imu_geometry.pose has constant 1 rad/s world-Z yaw in rotation;
    # every other scenario has constant orientation. Translation is separate.
    # This is a bound on the generator, NOT a bound measured on a native IMU.
    if packet.get('data_kind')!='SIMULATED_BLENDER': raise ValueError('Expected controlled Blender trace')
    calibration.update(angular_rate_bound_rad_s=1.,
        angular_rate_bound_basis='SIMULATED analytic pose(): |world-Z yaw rate| <= 1 rad/s; fixed pitch/roll')
    return calibration


def main():
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('--root',type=Path,required=True); p.add_argument('--output',type=Path,required=True)
    a=p.parse_args(); a.output.mkdir(parents=True,exist_ok=False)
    index=json.loads((a.root/'index.json').read_text()); baseline=ResearchAdapter('B0')
    rows=[]; previous={}; motion=[]; durations=[]
    for item in index:
        directory=case_directory(a.root,item); packet=json.loads((directory/'capture.json').read_text()); calibration=json.loads((directory/'calibration.json').read_text())
        simulated_motion_assumption(calibration,packet)
        metadata=json.loads((directory/'metadata.json').read_text())
        depth=np.load(directory/'depth.npy',allow_pickle=False); mask=np.load(directory/'mask.npy',allow_pickle=False)
        image=cv2.imread(str(directory/'rgb.png'))
        if image is None or image.shape[:2]!=depth.shape or depth.shape!=mask.shape: raise ValueError('Geometry export shape mismatch')
        result0=baseline.infer(image)
        start=time.perf_counter_ns(); result=replay(packet,calibration); durations.append((time.perf_counter_ns()-start)/1e6)
        value=result['points'][0]['result']; pixel=packet['ground_contacts'][0]['pixel']; u,v=int(pixel[0]),int(pixel[1])
        truth=metadata['reference_optical_m']
        predicted=float(result0.depth_cm[v,u]/100) if truth is not None and 0<=u<depth.shape[1] and 0<=v<depth.shape[0] and result0.validity[v,u] else None
        plane=np.array(metadata['ground_plane_world'])
        contact_world=metadata.get('ground_contact_world')
        if contact_world is not None and abs(plane@np.r_[contact_world,1])>1e-5: raise ValueError('Contact reference not on exported ground plane')
        row=dict(scenario=item['scenario'],frame=item['frame'],reference_optical_m=truth,geometry=value,
            m0_optical_m=predicted,alignment=result['alignment'],geometry_ms=durations[-1],
            angular_rate_bound_rad_s=result['angular_rate_bound_rad_s'],angular_rate_bound_basis=result['angular_rate_bound_basis'],
            input_hashes={name:sha256(directory/name) for name in ('rgb.png','depth.npy','mask.npy','metadata.json','capture.json','calibration.json')},
            contact_reason=metadata['contact_reason'],contact_eligible=metadata['contact_eligible'])
        rows.append(row)
        scenario=item['scenario']
        if scenario in previous:
            old=previous[scenario]
            k1=intrinsics(old['k']); k2=intrinsics(calibration['k'])
            r1=np.array(old['estimated_rotation'])
            r2=rotation(result['alignment']['quaternion'])@rotation(calibration['camera_to_device_wxyz'])
            homography=k2@r2.T@r1@np.linalg.inv(k1)
            projected=homography@np.r_[old['pixel'],1]; projected=projected[:2]/projected[2]
            actual=np.array(metadata['feature_pixel_continuous'])
            motion.append(dict(scenario=scenario,frame=item['frame'],observed_pixel=actual.tolist(),rotation_predicted_pixel=projected.tolist(),
                residual_px=float(np.linalg.norm(actual-projected)),source='Blender labeled feature projection; not a measured feature tracker'))
        estimated=rotation(result['alignment']['quaternion'])@rotation(calibration['camera_to_device_wxyz'])
        previous[scenario]=dict(k=calibration['k'],estimated_rotation=estimated.tolist(),pixel=metadata['feature_pixel_continuous'])
        print(item['scenario'],item['frame'],value['status'],value['reason'],flush=True)
    # Camera still produces the same frame while optional IMU/clock evidence is lost.
    directory=case_directory(a.root,index[0]); original=json.loads((directory/'capture.json').read_text()); calibration=json.loads((directory/'calibration.json').read_text())
    simulated_motion_assumption(calibration,original)
    for name in ('imu_missing','imu_stale','camera_clock_unknown'):
        packet=copy.deepcopy(original)
        if name=='imu_missing': packet['imu_samples']=[]
        if name=='imu_stale':
            # The camera advances while sensors stop; retain the original, now-old trace.
            packet['camera_source_s']+=1
        if name=='camera_clock_unknown': packet['clock_verified']=False
        out=replay(packet,calibration)
        rows.append(dict(scenario=name,frame=0,reference_optical_m=rows[0]['reference_optical_m'],geometry=out['points'][0]['result'],
            m0_optical_m=rows[0]['m0_optical_m'],alignment=out['alignment'],fault_injection=True,note='Same original camera frame, only inertial/clock evidence changed'))
    valid=[r for r in rows if r['geometry']['status']=='VALID_RESEARCH' and r['reference_optical_m'] is not None]
    eligible=[r for r in rows if r.get('contact_eligible')]
    m0=[r for r in rows if not r.get('fault_injection') and r.get('m0_optical_m') is not None and r['reference_optical_m'] is not None]
    paired=[r for r in valid if r.get('m0_optical_m') is not None]
    contained=[bool(r['geometry']['bounds_m'][0]<=r['reference_optical_m']<=r['geometry']['bounds_m'][1]) for r in valid]
    summary=dict(data_kind='SYNTHETIC_BLENDER_AND_LABELED_FAULT_REPLAY',conditions=len(rows),rendered_frames=len(index),
        geometry_valid=len(valid),geometry_coverage_all=len(valid)/len(rows),geometry_coverage_rendered=len(valid)/len(index),
        contact_eligible=len(eligible),status_counts=dict(Counter(r['geometry']['status'] for r in rows)),
        reason_counts=dict(Counter(r['geometry']['reason'] or 'VALID' for r in rows)),
        geometry=statistics([r['geometry']['optical_m']-r['reference_optical_m'] for r in valid]),
        m0_all_observable=statistics([r['m0_optical_m']-r['reference_optical_m'] for r in m0]),
        m0_coverage_rendered=len(m0)/len(index),m0_accuracy_excludes_duplicate_fault_replays=True,
        m0_on_geometry_valid=statistics([r['m0_optical_m']-r['reference_optical_m'] for r in paired]),
        geometry_minus_m0=statistics([r['geometry']['optical_m']-r['m0_optical_m'] for r in paired]),
        bounded_reference_count=sum(contained),bounded_reference_denominator=len(contained),
        mean_interval_width_m=float(np.mean([r['geometry']['bounds_m'][1]-r['geometry']['bounds_m'][0] for r in valid])) if valid else None,
        replay_latency_ms=dict(p50=float(np.percentile(durations,50)),p95=float(np.percentile(durations,95))),
        caveat='Controlled geometry/labels and synthetic IMU; uncertainty containment is not native calibration or a probability guarantee. No SAFE/audio publication.')
    stress=[]
    for item in index:
        directory=case_directory(a.root,item); packet=json.loads((directory/'capture.json').read_text()); calibration=json.loads((directory/'calibration.json').read_text())
        simulated_motion_assumption(calibration,packet)
        calibration['height_m']+=.005; calibration['k'][0]+=.5; calibration['k'][2]-=.25
        calibration['camera_to_device_wxyz']=[float(np.cos(.003/2)),float(np.sin(.003/2)),0,0]
        calibration['camera_timing_bound_s']=.001; packet['camera_source_s']+=.001
        packet['ground_contacts'][0]['pixel'][0]+=.25; packet['ground_contacts'][0]['pixel'][1]+=.25
        value=replay(packet,calibration)['points'][0]['result']
        reference=json.loads((directory/'metadata.json').read_text())['reference_optical_m']
        stress.append(dict(scenario=item['scenario'],frame=item['frame'],reference_optical_m=reference,result=value))
    valid_stress=[r for r in stress if r['result']['status']=='VALID_RESEARCH' and r['reference_optical_m'] is not None]
    stress_summary=dict(data_kind='CONTROLLED_SIMULATED_CALIBRATION_BIAS',
        assumptions='height +5mm; fx +0.5px; cx -0.25px; pixel +0.25px; extrinsic pitch +0.003rad; camera time +1ms with declared timing bound 1ms',
        error=statistics([r['result']['optical_m']-r['reference_optical_m'] for r in valid_stress]),
        contained=sum(int(r['result']['bounds_m'][0]<=r['reference_optical_m']<=r['result']['bounds_m'][1]) for r in valid_stress),
        denominator=len(valid_stress),conditions=len(stress),coverage=len(valid_stress)/len(stress))
    (a.output/'results.json').write_text(json.dumps(dict(status='COMPLETED',summary=summary,rows=rows,motion=motion,
        motion_orientation_source='timestamp-aligned synthetic IMU with SLERP, not GT pose substitution',
        perturbation_summary=stress_summary,perturbation_rows=stress),indent=2,allow_nan=False)+'\n')


if __name__=='__main__': main()
