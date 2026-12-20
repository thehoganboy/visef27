"""Reproducible HE-007 ablation: synthetic GT and predicted evidence stay separate."""
import argparse,copy,hashlib,json,math,subprocess,sys,time,types
from pathlib import Path
import cv2
import numpy as np
import config
import depth_engine,motion_ttc,auditory_budget
from hazard_assessment import swept_aabb
from research_depth_models import ResearchAdapter
from system_health import SystemHealth


def baseline():
 saved={n:sys.modules.get(n) for n in ('depth_engine','motion_ttc','auditory_budget')}
 modules=[]
 try:
  for name in saved:
   module=types.ModuleType(name);sys.modules[name]=module
   code=subprocess.check_output(['git','show','b944851:'+name+'.py'],text=True,encoding='utf-8')
   exec(compile(code,'b944851:'+name+'.py','exec'),module.__dict__);modules.append(module)
 finally:
  for name,module in saved.items(): sys.modules[name]=module
 return modules


def finite(x): return float(x) if math.isfinite(x) else None

def stats(rows):
 keys=[]; misses=false=unavailable=0; leads=[]
 for r in rows:
  known=r['prediction'] is not None
  unavailable+=not known
  if r['gt_hazard'] and known and not r['prediction']: misses+=1
  if not r['gt_hazard'] and known and r['prediction']: false+=1
  if r['gt_hazard'] and r['prediction']: leads.append(max(r['time_s'],r['gt_event_s'])-r['time_s'])
 times=[r['engine_ms'] for r in rows]
 adjusted=[max(r['time_s'],r['gt_event_s'])-r['time_s']-(r['engine_ms']+r['detector_ms']+(r['model_total_ms'] or 0))/1000 for r in rows if r['gt_hazard'] and r['prediction']]
 # Unavailable is reported separately, not silently counted as a correct negative.
 return dict(frames=len(rows),gt_positive=sum(r['gt_hazard'] for r in rows),missed_hazards=sum(r['gt_hazard'] and r['prediction'] is not True for r in rows),known_negative_misses=misses,unavailable_gt_positive=sum(r['gt_hazard'] and r['prediction'] is None for r in rows),false_alarms=false,
  unavailable=unavailable,coverage=(len(rows)-unavailable)/len(rows),warning_lead_time_s=dict(count=len(leads),min=min(leads) if leads else None,median=float(np.median(leads)) if leads else None),
  host_latency_adjusted_lead_s=dict(count=len(adjusted),min=min(adjusted) if adjusted else None,median=float(np.median(adjusted)) if adjusted else None),
  latency_ms={p:float(np.percentile(times,n)) for p,n in [('p50',50),('p95',95),('p99',99)]})


def main():
 p=argparse.ArgumentParser(description=__doc__);p.add_argument('--root',type=Path,required=True);p.add_argument('--output',type=Path,required=True);a=p.parse_args();a.output.mkdir(parents=True,exist_ok=False)
 index=json.loads((a.root/'index.json').read_text()); old_depth,old_motion,old_budget=baseline()
 adapter=ResearchAdapter('B0'); pools={}; rows=[]; evidence=[]; inference=[]
 def engines(split,scenario,version):
  key=(split,scenario,version)
  if key not in pools:
   clock=[1.]
   pools[key]=dict(clock=clock,health=SystemHealth(audio_enabled=False,clock=lambda clock=clock:clock[0]),generation=None,engine=None,budget=None)
  return pools[key]
 for metadata in index:
  directory=a.root/metadata['case_id']; image=cv2.imread(str(directory/'rgb.png'))
  if image is None: raise ValueError('Missing RGB')
  t=metadata['time_s']; now=t+1; kind=metadata['hazard_type']; center=np.array(metadata['center_m']); size=np.array(metadata['extent_m']); velocity=np.array(metadata['velocity_m_s'])
  event=metadata['gt_event_s']; truth=metadata['gt_contact_active'] or (event is not None and t<=event<=t+metadata['prediction_horizon_s'])
  # Oracle evidence is explicitly not detector reach/performance. No projected 3D
  # extent from a 2D box is used in the predicted geometry branch.
  d=math.nan if kind=='DROP_OFF' else float((center[2]-size[2]/2)*100)
  camera=metadata['camera']; transform=np.array(camera['world_to_camera_cv'])
  body_origin_height=float(camera['camera_to_world_cv'][2][3])  # Generator's co-located body/camera origin.
  corners=np.array([[center[0]+sx*size[0]/2,center[2]+sz*size[2]/2,body_origin_height-center[1]-sy*size[1]/2,1] for sx in (-1,1) for sy in (-1,1) for sz in (-1,1)])
  camera_points=(transform@corners.T).T
  projected=np.c_[camera['fx']*camera_points[:,0]/camera_points[:,2]+camera['cx'],camera['fy']*camera_points[:,1]/camera_points[:,2]+camera['cy']]
  lo=np.floor(projected.min(axis=0)).astype(int); hi=np.ceil(projected.max(axis=0)).astype(int)
  bbox=(int(lo[0]),int(lo[1]),int(hi[0]-lo[0]),int(hi[1]-lo[1])); x,y=int((lo[0]+hi[0])/2),int((lo[1]+hi[1])/2)
  pan=float(np.clip(2*x/image.shape[1]-1,-1,1))
  obs=depth_engine.SingleObstacle(1,x,y,bbox,pan,.6,d,kind if kind!='OBSTACLE' else 'OBJECT',math.nan,False,measurement_basis='BODY_FORWARD_Z_GT_SYNTHETIC' if kind!='DROP_OFF' else 'NONMETRIC_CUE')
  oracle=depth_engine.ObstacleDetectionResult(x,y,obs.bbox,obs.pan,.6,d,obs.mode_text,math.nan,False,{'LEFT':350.,'CENTER':350.,'RIGHT':350.},[obs])
  prediction=adapter.infer(image)
  raw=cv2.resize(prediction.raw,(image.shape[1],image.shape[0]),interpolation=cv2.INTER_LINEAR)
  norm=((raw-raw.min())/max(float(np.ptp(raw)),1e-6)*255).astype(np.uint8)
  inference.append(dict(case_id=metadata['case_id'],model_id=prediction.model_id,calibration_status=prediction.calibration_status,latency_ms=prediction.latency_ms))
  for split in ('GT_EVIDENCE','PREDICTED_EVIDENCE'):
   for version in ('B0','B1','B2','B3'):
    state=engines(split,metadata['scenario'],version); state['clock'][0]=now; health=state['health']; start=time.perf_counter_ns()
    if split=='GT_EVIDENCE': scene=copy.deepcopy(oracle)
    else:
     detector=old_depth.DepthEstimator if version=='B0' else depth_engine.DepthEstimator
     scene=detector.__new__(detector).detect_obstacle(norm,raw,frame_bgr=image)
    detector_ms=(time.perf_counter_ns()-start)/1e6
    start=time.perf_counter_ns()
    key=int(round(t*10))+1
    health.camera_frame(key,now); ticket=health.begin(key,now)
    if ticket is None: raise RuntimeError('Replay frame rejected')
    validator=old_depth.inference_health_error if version=='B0' else depth_engine.inference_health_error
    error=validator(scene)
    kin=None
    if error:
     health.finish(ticket,error=error)
    else:
     if state['generation']!=ticket.generation:
      state['engine']=old_motion.KinematicsEngine() if version=='B0' else motion_ttc.KinematicsEngine()
      state['budget']=old_budget.AuditoryBudgetManager() if version=='B0' else auditory_budget.AuditoryBudgetManager()
      state['generation']=ticket.generation
     kin=state['engine'].compute(scene,now,frame_id=key)
     decision=state['budget'].coordinate(scene,kin)
     health.finish(ticket,decision)
    decision=health.output()
    observed=decision.threat_level in ('WARNING','CRITICAL')
    prediction_flag=True if observed else False if decision.threat_level=='SAFE' else None
    status=decision.threat_level
    if version in ('B2','B3'):
     history=state.setdefault('geometry_history',[])
     history.append((t,center.copy()))
     if len(history)>config.MOTION_HISTORY_LEN: history.pop(0)
     if split=='PREDICTED_EVIDENCE' or not metadata['geometry_applicable'] or len(history)<3:
      prediction_flag=None; status='UNAVAILABLE_UNVERIFIED_3D_BOUNDS'
     else:
      error=[.15]*3 if version=='B3' else [0]*3; v_error=[.04]*3 if version=='B3' else [0]*3
      # Estimate all velocity components from the same supplied pose history;
      # never give geometry an instantaneous oracle-velocity advantage at frame 0.
      ht=np.array([p[0]-history[0][0] for p in history]); hp=np.array([p[1] for p in history])
      dt=ht-ht.mean(); estimated_v=np.sum(dt[:,None]*(hp-hp.mean(axis=0)),axis=0)/float(dt@dt)
      geom=swept_aabb(metadata['body_min_m'],metadata['body_max_m'],(center-size/2).tolist(),(center+size/2).tolist(),estimated_v.tolist(),metadata['prediction_horizon_s'],error,v_error,metadata['parameter_provenance'])
      prediction_flag=geom['status']=='POSSIBLE_INTERSECTION' if geom['status']!='UNAVAILABLE' else None; status=geom['status']
    elapsed=(time.perf_counter_ns()-start)/1e6
    rows.append(dict(split=split,version=version,case_id=metadata['case_id'],scenario=metadata['scenario'],time_s=t,gt_event_s=event,gt_hazard=truth,prediction=prediction_flag,status=status,engine_ms=elapsed,detector_ms=detector_ms,model_total_ms=prediction.latency_ms["total"] if split=="PREDICTED_EVIDENCE" else None,
     interpretation='Research comparison only; geometry never updates production audio'))
    if version=='B1' and kin is not None: evidence.extend(dict(split=split,case_id=metadata['case_id'],evidence=x) for x in kin.hazard_evidence.values())
  print(metadata['case_id'],flush=True)
 summary={split:{version:stats([r for r in rows if r['split']==split and r['version']==version]) for version in ('B0','B1','B2','B3')} for split in ('GT_EVIDENCE','PREDICTED_EVIDENCE')}
 # Stable microbenchmark isolates the policy from ORT, rendering and file I/O.
 from hazard_assessment import classify
 samples=[]
 for i in range(10000):
  start=time.perf_counter_ns();classify(260,.8,'OBSTACLE','CLOSING');samples.append((time.perf_counter_ns()-start)/1e6)
 result=dict(data_kind='SYNTHETIC_BLENDER_RESEARCH_ONLY',baseline='b944851',source_commit=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip(),
  summary=summary,rows=rows,model_inference=inference,evidence=evidence,
  policy_only_latency_ms={p:float(np.percentile(samples,n)) for p,n in [('p50',50),('p95',95),('p99',99)]},
  warning_lead_time_definition='per positive frame with a warning: oracle event minus current frame time, not independent scene samples',
  exclusions='Predicted geometry unavailable: no validated monocular 3D extent/intrinsic uncertainty. No GT dimensions leaked into predicted evidence. Unavailable not counted as correct negatives.',
  execution_profile='CONTROLLED_RESEARCH raw model + real detector + kinematics + budget + health output; production model-approval gate not bypassed in application; no audio/device output from this benchmark',
  parameters=dict(position_error_m=[.15]*3,velocity_error_m_s=[.04]*3,provenance='Fixed synthetic uncertainty box, not native calibration; declared before results'),
  manifest={p.relative_to(a.root).as_posix():hashlib.sha256(p.read_bytes()).hexdigest() for p in a.root.rglob('*') if p.is_file()})
 (a.output/'results.json').write_text(json.dumps(result,indent=2,allow_nan=False)+'\n')
if __name__=='__main__': main()
