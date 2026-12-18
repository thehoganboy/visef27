"""Blender headless geometric RGB/depth/mask generator (synthetic evidence only).

blender --background --python blender_near_range.py -- --output DIR --variants 4
"""
import argparse
import json
import math
from pathlib import Path
import random
import sys
import bpy
import numpy as np
from mathutils import Vector
from mathutils.bvhtree import BVHTree
sys.path.insert(0,str(Path(__file__).parent))
from near_range_geometry import ray_to_optical, geometry_partition


def material(name,color,noise=False):
    m=bpy.data.materials.new(name); m.diffuse_color=(*color,1); m.use_nodes=True
    bsdf=m.node_tree.nodes.get('Principled BSDF'); bsdf.inputs['Base Color'].default_value=(*color,1)
    if noise:
        texture=m.node_tree.nodes.new('ShaderNodeTexNoise'); texture.inputs['Scale'].default_value=12
        ramp=m.node_tree.nodes.new('ShaderNodeValToRGB')
        ramp.color_ramp.elements[0].color=(*[v*.35 for v in color],1)
        ramp.color_ramp.elements[1].color=(*color,1)
        m.node_tree.links.new(texture.outputs['Fac'],ramp.inputs[0]); m.node_tree.links.new(ramp.outputs[0],bsdf.inputs['Base Color'])
    return m


def box(name,location,scale,mat):
    bpy.ops.mesh.primitive_cube_add(size=1,location=location)
    obj=bpy.context.object; obj.name=name; obj.scale=scale; obj.data.materials.append(mat)
    return obj


def ground_truth(camera,width,height):
    deps=bpy.context.evaluated_depsgraph_get(); vertices=[]; polygons=[]; ids=[]; names={}
    for object_id,obj in enumerate([o for o in bpy.context.scene.objects if o.type=='MESH'],1):
        evaluated=obj.evaluated_get(deps); mesh=evaluated.to_mesh(); offset=len(vertices)
        vertices.extend([evaluated.matrix_world@v.co for v in mesh.vertices])
        polygons.extend([tuple(offset+i for i in p.vertices) for p in mesh.polygons])
        ids.extend([object_id]*len(mesh.polygons)); names[object_id]=obj.name
        evaluated.to_mesh_clear()
    tree=BVHTree.FromPolygons(vertices,polygons,all_triangles=False)
    fx=width*camera.data.lens/camera.data.sensor_width; fy=fx; cx=width/2; cy=height/2
    ray=np.full((height,width),np.nan,np.float32); mask=np.zeros((height,width),np.uint16)
    rotation=camera.matrix_world.to_3x3(); origin=camera.matrix_world.translation
    for v in range(height):
        for u in range(width):
            local=Vector(((u+.5-cx)/fx,-(v+.5-cy)/fy,-1)).normalized()
            _,_,face,distance=tree.ray_cast(origin,rotation@local,100)
            if face is not None:
                ray[v,u]=distance; mask[v,u]=ids[face]
    depth=ray_to_optical(ray,fx,fy,cx,cy)
    flip=np.diag([1,-1,-1,1])
    camera_to_world=np.array(camera.matrix_world)@flip
    return depth,ray,mask,dict(fx=fx,fy=fy,cx=cx,cy=cy,pixel_centers='u+0.5,v+0.5',
        camera_to_world_cv=camera_to_world.tolist(),world_to_camera_cv=np.linalg.inv(camera_to_world).tolist(),object_ids=names)


def scene(output,kind,variant,distance,verify=False):
    seed=5005+variant*100+('plane','pole','chair','box','table','low','overhead','corridor').index(kind)
    rng=random.Random(seed)
    bpy.ops.object.select_all(action='SELECT'); bpy.ops.object.delete(use_global=False)
    s=bpy.context.scene; s.render.engine='CYCLES'; s.cycles.device='CPU'; s.cycles.samples=8
    s.cycles.seed=seed; s.render.threads_mode='FIXED'; s.render.threads=2
    width,height=320,240
    s.render.resolution_x=width; s.render.resolution_y=height; s.render.resolution_percentage=100
    s.render.image_settings.file_format='PNG'; s.render.film_transparent=False
    s.world.color=(.15,.15,.15)
    color=[rng.uniform(.25,.8) for _ in range(3)]
    target=material('target',color,variant%2==1)
    room=material('room',(.5,.55,.6),True)
    camera_height={'low':.25,'chair':.65,'table':.8,'box':.45}.get(kind,1.)
    bpy.ops.object.camera_add(location=(0,0,camera_height)); camera=bpy.context.object; s.camera=camera
    camera.data.lens=24; camera.data.sensor_width=32; camera.data.sensor_fit='HORIZONTAL'
    yaw=0 if verify else (variant%3-1)*.06
    pitch=0 if verify else (variant%2)*-.06
    camera.rotation_euler=Vector((yaw,1,pitch)).to_track_quat('-Z','Y').to_euler()
    # Plane verification is frontoparallel; all rays must have exactly the same optical Z.
    if kind=='plane':
        box('known_front_plane',(0,distance+.025,1),(20,.05,20),target)
    else:
        box('floor',(0,3,-.025),(8,8,.05),room)
        box('back_wall',(0,4.05,1.5),(8,.1,3),room)
        if kind=='pole':
            bpy.ops.mesh.primitive_cylinder_add(vertices=24,radius=.025,depth=1.8,location=(0,distance+.025,.9))
            bpy.context.object.name='narrow_pole'; bpy.context.object.data.materials.append(target)
        elif kind in ('box','low'):
            height_obj=.18 if kind=='low' else .6
            box(kind,(0,distance+.15,height_obj/2),(.4,.3,height_obj),target)
        elif kind in ('chair','table'):
            z=.45 if kind=='chair' else .75
            box('seat_or_table',(0,distance+.3,z),(.6,.6,.06),target)
            for x in (-.25,.25):
                for dy in (.05,.55): box('leg',(x,distance+dy,z/2),(.05,.05,z),target)
            if kind=='chair': box('chair_back',(0,distance+.58,.7),(.6,.05,.5),target)
        elif kind=='overhead': box('overhead',(0,distance+.12,1.35),(.7,.24,.25),target)
        else:
            box('left_wall',(-.8,1.5,1.2),(.1,3,2.4),room)
            box('right_wall',(.8,1.5,1.2),(.1,3,2.4),room)
            box('near_box',(-.25,distance+.15,.6),(.3,.3,1.2),target)
            box('far_box',(.35,distance+.55,.3),(.4,.3,.6),target)
    bpy.ops.object.light_add(type='AREA',location=(-1,-.5,3))
    bpy.context.object.data.energy=(30,150,500,1000)[variant%4]; bpy.context.object.data.shape='DISK'; bpy.context.object.data.size=3
    bpy.context.view_layer.update()
    depth,ray,mask,metadata=ground_truth(camera,width,height)
    background={'floor','back_wall','left_wall','right_wall'}
    target_ids=[int(k) for k,name in metadata['object_ids'].items() if name not in background]
    visible=int(np.isin(mask,target_ids).sum())
    if visible<16: raise ValueError('Target is outside camera field of view')
    if verify:
        error=float(np.nanmax(abs(depth-distance)))
        if error>2e-5: raise ValueError(f'Plane depth convention failed: {error}')
        metadata['plane_verification_max_error_m']=error
        metadata['ray_distance_corner_m']=float(ray[0,0])
    # Distance, lighting and viewpoint variants of one geometry stay in one group.
    geometry_id=kind
    directory=output/('verification-plane' if verify else f'{kind}-{variant}')
    directory.mkdir(parents=True,exist_ok=False)
    np.save(directory/'depth.npy',depth,allow_pickle=False)
    np.save(directory/'ray_distance.npy',ray,allow_pickle=False)
    np.save(directory/'mask.npy',mask,allow_pickle=False)
    metadata.update(data_kind='SYNTHETIC_GEOMETRY',scene_id=directory.name,geometry_id=geometry_id,
        partition='verification' if verify else geometry_partition(geometry_id),seed=seed,units='m',depth_convention='OPTICAL_AXIS_Z',
        nominal_target_front_world_y_m=distance,camera_origin_world=[0,0,camera_height],kind=kind,variant=variant,
        target_object_ids=target_ids,target_visible_pixels=visible,
        render=dict(engine='CYCLES',device='CPU',samples=8,width=width,height=height,blender=bpy.app.version_string),
        source='BVH intersections of evaluated Blender scene meshes, not AI predictions')
    (directory/'metadata.json').write_text(json.dumps(metadata,indent=2))
    s.render.filepath=str(directory/'rgb.png'); bpy.ops.render.render(write_still=True)
    return directory


def main():
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('--output',type=Path,required=True)
    p.add_argument('--variants',type=int,default=4)
    a=p.parse_args(sys.argv[sys.argv.index('--')+1:]); a.output.mkdir(parents=True,exist_ok=False)
    scene(a.output,'plane',0,.4,verify=True)
    distances=[.15,.25,.39,.4,.41,.6,.79,.8,.81,1.,1.5]
    for i,kind in enumerate(('plane','pole','chair','box','table','low','overhead','corridor')):
        for variant in range(a.variants): scene(a.output,kind,variant,distances[(i*3+variant)%len(distances)])


if __name__=='__main__': main()
