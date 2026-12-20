"""HE-007 fixed synthetic scenarios. BVH mesh oracle is independent of slab estimator.
blender --background --python blender_hazard_scenarios.py -- --output DIR
"""
import argparse,json,sys,math,shutil
from pathlib import Path
import bpy
import numpy as np
from mathutils import Vector,Quaternion
from mathutils.bvhtree import BVHTree
sys.path.insert(0,str(Path(__file__).parent))
from blender_near_range import box,material,ground_truth

BODY_MIN=[-.3,-.6,-.2]; BODY_MAX=[.3,1.2,.2]; H=3.; HEIGHT=1.2
# Synthetic experimental envelope, not anthropometric calibration. Frozen before evaluation.
SCENARIOS=[
 ('approach',[0,0,3],[.2,1,.2],[0,0,-2],'OBSTACLE'),
 ('near_miss',[.6,0,3],[.2,1,.2],[0,0,-2],'OBSTACLE'),
 ('crossing',[1,0,1],[.2,1,.2],[-1,0,-.8],'OBSTACLE'),
 ('parallel',[.7,0,2],[.2,1,.2],[0,0,-1],'OBSTACLE'),
 ('camera_rotation',[.8,0,3],[.2,1,.2],[0,0,0],'OBSTACLE'),
 ('thin',[0,0,3],[.015,1,.05],[0,0,-2],'OBSTACLE'),
 ('wide',[.8,0,3],[1.5,1,.2],[0,0,-2],'OBSTACLE'),
 ('overhead_clear',[0,-1.0,3],[.5,.2,.2],[0,0,-2],'OVERHEAD'),
 ('overhead_intersect',[0,-.55,3],[.5,.2,.2],[0,0,-2],'OVERHEAD'),
 ('stair_dropoff',[0,1.25,3],[.8,.1,.5],[0,0,-2],'DROP_OFF'),
 ('occlusion',[0,0,3],[.2,1,.2],[0,0,-2],'OBSTACLE')]


def world(p): return Vector((p[0],p[2],HEIGHT-p[1]))

def oracle_mesh(center,size):
 # Build actual box surface in world coordinates, independent of swept-aabb code.
 vertices=[world([center[i]+sign[i]*size[i]/2 for i in range(3)]) for sign in
  [(-1,-1,-1),(1,-1,-1),(1,1,-1),(-1,1,-1),(-1,-1,1),(1,-1,1),(1,1,1),(-1,1,1)]]
 faces=[(0,1,2,3),(4,7,6,5),(0,4,5,1),(1,5,6,2),(2,6,7,3),(3,7,4,0)]
 return BVHTree.FromPolygons(vertices,faces,all_triangles=False,epsilon=0)

def oracle_time(center,size,velocity):
 body=oracle_mesh([(a+b)/2 for a,b in zip(BODY_MIN,BODY_MAX)],[b-a for a,b in zip(BODY_MIN,BODY_MAX)])
 def hit(t): return bool(body.overlap(oracle_mesh([center[i]+velocity[i]*t for i in range(3)],size)))
 if hit(0): return 0.
 prior=0.
 for t in np.arange(.002,H+.0001,.002):
  if hit(float(t)):
   low,high=prior,float(t)
   for _ in range(18):
    mid=(low+high)/2
    if hit(mid): high=mid
    else: low=mid
   return high
  prior=float(t)
 return None

def main():
 p=argparse.ArgumentParser(); p.add_argument("--from-rendered",type=Path); p.add_argument('--output',type=Path,required=True)
 a=p.parse_args(sys.argv[sys.argv.index('--')+1:]);a.output.mkdir(parents=True,exist_ok=False)
 if a.from_rendered:
  # Preserve RGB/depth/mask bytes; correct only contact-state labels using BVH.
  shutil.copytree(a.from_rendered,a.output,dirs_exist_ok=True)
  rows=json.loads((a.output/'index.json').read_text())
  body=oracle_mesh([(x+y)/2 for x,y in zip(BODY_MIN,BODY_MAX)],[y-x for x,y in zip(BODY_MIN,BODY_MAX)])
  for row in rows:
   row['gt_contact_active']=bool(body.overlap(oracle_mesh(row['center_m'],row['extent_m'])))
   (a.output/row['case_id']/'scene.json').write_text(json.dumps(row,indent=2)+'\n')
  (a.output/'index.json').write_text(json.dumps(rows,indent=2)+'\n');return
 index=[]
 for case,(name,c,size,v,kind) in enumerate(SCENARIOS):
  collision=oracle_time(c,size,v)
  for frame,t in enumerate([0.,.2,.4,.6,.8,1.]):
   directory=a.output/(name+'-'+str(frame));directory.mkdir()
   bpy.ops.object.select_all(action='SELECT');bpy.ops.object.delete(use_global=False)
   scene=bpy.context.scene; scene.render.engine='CYCLES';scene.cycles.samples=4;scene.cycles.seed=7007+case*10+frame
   scene.render.threads_mode='FIXED';scene.render.threads=2
   scene.render.resolution_x=160;scene.render.resolution_y=120;scene.render.resolution_percentage=100
   scene.render.image_settings.file_format='PNG';scene.world.color=(.15,.15,.15)
   room=material('room',(.6,.6,.6),True); target=material('target',(.25,.55,.7),True)
   box('floor',(0,5,-.025),(12,18,.05),room)
   position=[c[i]+v[i]*t for i in range(3)]
   ob=box('hazard',world(position),(size[0],size[2],size[1]),target)
   if kind=='DROP_OFF':
    bpy.data.objects.remove(ob,do_unlink=True)
    # Visual missing support is a separate surface, not a fictitious obstacle distance.
    floor=bpy.data.objects.get('floor'); bpy.data.objects.remove(floor,do_unlink=True)
    edge=position[2]-size[2]/2
    box('near-ground',(0,edge/2,-.025),(12,max(.01,edge),.05),room)
    box('lower-ground',(0,edge+3,-.35),(12,6,.05),room)
   if name=='occlusion': box('occluder',(0,1.5,1.2),(1,.03,1.5),room)
   bpy.ops.object.camera_add(location=(0,0,HEIGHT));camera=bpy.context.object;scene.camera=camera
   q=Vector((0,1,-.15)).to_track_quat('-Z','Y')
   if name=='camera_rotation': q=Quaternion((0,0,1),.4*t)@q
   camera.rotation_euler=q.to_euler();camera.data.lens=24;camera.data.sensor_width=32;camera.data.sensor_fit='HORIZONTAL'
   bpy.ops.object.light_add(type='AREA',location=(0,-1,4));bpy.context.object.data.energy=500;bpy.context.object.data.size=4
   bpy.context.view_layer.update()
   # hide_render volumes excluded from image GT, support loss remains oracle-labeled.
   depth,ray,mask,meta=ground_truth(camera,160,120)
   np.save(directory/'depth.npy',depth);np.save(directory/'mask.npy',mask)
   scene.render.filepath=str(directory/'rgb.png');bpy.ops.render.render(write_still=True)
   row=dict(case_id=directory.name,scenario=name,time_s=t,center_m=position,extent_m=size,velocity_m_s=v,
     body_min_m=BODY_MIN,body_max_m=BODY_MAX,prediction_horizon_s=H,hazard_type=kind,
     gt_contact_active=bool(oracle_mesh([(a+b)/2 for a,b in zip(BODY_MIN,BODY_MAX)],[b-a for a,b in zip(BODY_MIN,BODY_MAX)]).overlap(oracle_mesh(position,size))),gt_event_s=collision,gt_kind='LOSS_OF_SUPPORT' if kind=='DROP_OFF' else 'BODY_CONTACT',
     gt_method='independent Blender BVH surface overlap, 2ms scan then 18 bisections; boxes and linear trajectories',
     data_kind='SYNTHETIC_BLENDER',coordinate_frame='BODY_RH_X_RIGHT_Y_DOWN_Z_FORWARD',camera=meta,geometry_applicable=name!='camera_rotation',
     parameter_provenance='HE007 frozen experimental body/camera envelope, no native anthropometric validation')
   (directory/'scene.json').write_text(json.dumps(row,indent=2)+'\n');index.append(row)
 (a.output/'index.json').write_text(json.dumps(index,indent=2)+'\n')
if __name__=='__main__': main()
