"""HE-006 extension of HE-005 meshes/BVH renderer. All traces are SIMULATED.
blender --background --python blender_imu_geometry.py -- --output DIR
"""
import argparse
import json
import math
from pathlib import Path
import sys
import bpy
import numpy as np
from mathutils import Vector,Quaternion,Matrix
from bpy_extras.object_utils import world_to_camera_view
sys.path.insert(0,str(Path(__file__).parent))
from blender_near_range import box,material,ground_truth


def pose(kind,t,height):
    center=.05
    position=Vector(((t-center)*2.5 if kind=='translation' else 0,0,height))
    pitch=0 if kind in ('horizon','overhead') else max(.4,height/3)
    q=Vector((0,1,-pitch)).to_track_quat('-Z','Y')
    yaw=t-center if kind=='rotation' else 0
    roll=.08 if kind=='static-1.8' else 0
    q=Quaternion((0,0,1),yaw)@q@Quaternion((0,0,1),roll)
    return position,q


def cv_rotation(q):
    return np.array(q.to_matrix())@np.diag([1,-1,-1])


def quat_array(r):
    q=Matrix(r.tolist()).to_quaternion()
    return [q.w,q.x,q.y,q.z]


def main():
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('--output',type=Path,required=True)
    a=p.parse_args(sys.argv[sys.argv.index('--')+1:]); a.output.mkdir(parents=True,exist_ok=False)
    scenarios=[('static-0.6',.6,1),('static-1.2',1.2,1),('static-1.8',1.8,1),
               ('rotation',1.2,3),('translation',1.2,3),('object-motion',1.2,3),
               ('overhead',1.2,1),('occluded',1.2,1),('slope',1.2,1),('stairs',1.2,1),('horizon',1.2,1)]
    index=[]
    for scenario,height,count in scenarios:
        base=material('room-'+scenario,(.6,.6,.6),True); target=material('target-'+scenario,(.3,.6,.4),True)
        trace=[]
        for step in range(6):
            t=step*.02; _,q=pose(scenario,t,height); r=cv_rotation(q)
            angular=r.T@np.array([0,0,1.]) if scenario=='rotation' else np.zeros(3)
            trace.append(dict(timestamp_s=t,quaternion_wxyz=quat_array(r),gravity_down_m_s2=(r.T@np.array([0,0,-9.80665])).tolist(),
                angular_velocity_rad_s=angular.tolist(),linear_acceleration_m_s2=[0,0,0],source='BLENDER_CAMERA_POSE_SIMULATED',
                timebase='BLENDER:'+scenario,quality='SIMULATED',timestamp_uncertainty_s=.0001))
        for frame in range(count):
            t=.01+frame*.04
            bpy.ops.object.select_all(action='SELECT'); bpy.ops.object.delete(use_global=False)
            s=bpy.context.scene; s.render.engine='CYCLES'; s.cycles.samples=8; s.cycles.seed=6006+frame
            s.render.threads_mode='FIXED'; s.render.threads=2
            s.render.resolution_x=320; s.render.resolution_y=240; s.render.resolution_percentage=100
            s.render.image_settings.file_format='PNG'; s.unit_settings.system='METRIC'; s.unit_settings.scale_length=1
            s.world.color=(.3,.3,.3)
            floor=box('floor',(0,25,-.025),(200,150,.05),base)
            if scenario=='slope':
                floor.rotation_euler[0]=.08
                floor.location=floor.rotation_euler.to_matrix()@Vector((0,25,-.025))
            moving_x=(t-.05)*3.75 if scenario=='object-motion' else 0
            box('ground_object',(moving_x,1.5,.4),(.4,.4,.8),target)
            anchor=Vector((moving_x-.23,1.295,0))
            contact=True; reason=None
            if scenario=='overhead':
                bpy.data.objects.remove(bpy.data.objects['ground_object'],do_unlink=True)
                box('hanging',(0,1.5,1.8),(.5,.4,.4),target); anchor=Vector((0,1.3,1.7)); contact=False; reason='OVERHEAD'
            elif scenario=='occluded':
                box('occluder',(-.2,.8,.4),(.8,.3,.8),target); contact=False; reason='OCCLUDED_CONTACT'
            elif scenario=='slope': contact=False; reason='SLOPED_GROUND'
            elif scenario=='stairs':
                box('step',(0,1.1,.15),(1,.8,.3),target); anchor=Vector((-.23,1,.3)); contact=False; reason='STAIRCASE'
            elif scenario=='horizon': anchor=Vector((0,50,0))
            position,q=pose(scenario,t,height)
            bpy.ops.object.camera_add(location=position); camera=bpy.context.object; s.camera=camera; camera.rotation_euler=q.to_euler()
            camera.data.lens=24; camera.data.sensor_width=32; camera.data.sensor_fit='HORIZONTAL'; camera.data.clip_end=200
            bpy.ops.object.light_add(type='AREA',location=(0,-1,4)); bpy.context.object.data.energy=500; bpy.context.object.data.size=3
            bpy.context.view_layer.update()
            normal=(floor.rotation_euler.to_matrix()@Vector((0,0,1))).normalized()
            surface=floor.matrix_world@Vector((0,0,.5))
            ground_plane=[*list(normal),-normal.dot(surface)]
            depth,ray,mask,metadata=ground_truth(camera,320,240)
            projected=world_to_camera_view(s,camera,anchor)
            feature=[float(projected.x*320),float((1-projected.y)*240)]
            u,v=int(feature[0]),int(feature[1])
            visible=0<=u<320 and 0<=v<240 and projected.z>0
            floor_id=next(int(k) for k,name in metadata['object_ids'].items() if name=='floor')
            if not visible: contact=False; reason='OUTSIDE_VIEW'
            elif mask[v,u]!=floor_id and scenario not in ('overhead','stairs','occluded'): contact=False; reason='NOT_VISIBLE_GROUND'
            point_pixel=[u+.5,v+.5]
            reference=float(depth[v,u]) if visible and np.isfinite(depth[v,u]) else None
            rwc=np.array(camera.matrix_world)[:3,:3]@np.diag([1,-1,-1])
            bounds=[.01,1,1,.5,.5,.5,.5,.005,.0001,1.]
            if scenario=='horizon': bounds[7]=.03
            calibration=dict(k=[metadata['fx'],metadata['fy'],metadata['cx'],metadata['cy']],height_m=height,bounds=bounds,
                camera_to_device_wxyz=[1,0,0,0],transform_verified=True,pixel_transform_verified=True,
                image_to_calibrated=np.eye(3).tolist(),intrinsics_verified=True,rectified=True,imu_validated=True,
                camera_timing_bound_s=.0001,angular_rate_bound_rad_s=1.,
                angular_rate_bound_basis='SIMULATED analytic pose(): |world-Z yaw rate| <= 1 rad/s; fixed pitch/roll',
                provenance='Controlled Blender pinhole/pose/height; bounds are experimental perturbation boxes, not native sensor calibration')
            packet=dict(schema=1,data_kind='SIMULATED_BLENDER',frame_id=frame,camera_source_s=t,camera_timebase='BLENDER:'+scenario,
                camera_arrival_s=t+.003,health_arrival_s=t+.003,clock_verified=True,imu_samples=trace,
                ground_contacts=[dict(label='geometry-labeled ground/reference pixel',pixel=point_pixel,verified_ground_contact=contact,reference_optical_m=reference)],
                calibration_status='UNVERIFIED')
            folder=a.output/(scenario+'-'+str(frame)); folder.mkdir()
            np.save(folder/'depth.npy',depth,allow_pickle=False); np.save(folder/'mask.npy',mask,allow_pickle=False)
            np.save(folder/'ray_distance.npy',ray,allow_pickle=False)
            point_camera=np.array([(point_pixel[0]-metadata['cx'])/metadata['fx'],(point_pixel[1]-metadata['cy'])/metadata['fy'],1.])*(reference or 0)
            gravity_camera=rwc.T@np.array([0,0,-1.])
            point_world=np.array(position)+rwc@point_camera
            metadata.update(data_kind='SIMULATED_BLENDER',scenario=scenario,frame=frame,timestamp_s=t,seed=6006+frame,
                ground_plane_world=ground_plane,ground_contact_world=point_world.tolist() if contact else None,reference_anchor_world=list(anchor),contact_reason=reason,
                ground_surfaces=[ground_plane,[0,0,1,-.3]] if scenario=='stairs' else [ground_plane],
                camera_to_world_cv=np.array(camera.matrix_world).dot(np.diag([1,-1,-1,1])).tolist(),quaternion_camera_to_world_wxyz=quat_array(rwc),
                feature_pixel_continuous=feature,feature_world=list(anchor),reference_optical_m=reference,contact_eligible=contact,
                reference_ray_m=float(np.linalg.norm(point_camera)) if reference else None,
                reference_horizontal_m=float(np.linalg.norm(point_camera-gravity_camera*(gravity_camera@point_camera))) if reference else None,
                pixel_centers='u+0.5,v+0.5',render=dict(engine='CYCLES',samples=8,width=320,height=240,blender=bpy.app.version_string))
            for name,data in [('capture',packet),('calibration',calibration),('metadata',metadata)]:
                (folder/(name+'.json')).write_text(json.dumps(data,indent=2,allow_nan=False))
            s.render.filepath=str(folder/'rgb.png'); bpy.ops.render.render(write_still=True)
            index.append(dict(case_id=folder.name,scenario=scenario,frame=frame))
    (a.output/'index.json').write_text(json.dumps(index,indent=2)+'\n')


if __name__=='__main__': main()
