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

VERSIONS=('B0','B1','G2_GEOMETRY_ONLY','G3_BOUNDED_GEOMETRY_ONLY','B2_INTEGRATED','B3_BOUNDED_INTEGRATED')

def fuse_research(b1_level,geometry_status):
 """Additive research union; no unverified geometry may clear B1 evidence.

 UNAVAILABLE falls back exactly to the health-accepted B1 decision. A negative
 geometry result is not clearance. Geometry can add WARNING, never lower CRITICAL.
 This helper never writes a production budget decision or audio mailbox.
 """
 fallback=geometry_status=='UNAVAILABLE'
 if b1_level=='CRITICAL': return 'CRITICAL',fallback,'PRESERVE_B1_CRITICAL'
 if geometry_status=='POSSIBLE_INTERSECTION' and b1_level!='WARNING':
  return 'WARNING',False,'ADD_GEOMETRY_WARNING_RESEARCH_ONLY'
 return b1_level,fallback,'FALLBACK_TO_B1' if fallback else 'PRESERVE_B1_NO_CLEARANCE'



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
  latency_ms={p:float(np.percentile(times,n)) for p,n in [('p50',50),('p95',95),('p99',99)]},
  geometry_available=sum(r.get('geometry_available',False) for r in rows),
  fallback_frames=sum(r.get('fallback_used',False) for r in rows),
  fallback_gt_positive=sum(r['gt_hazard'] and r.get('fallback_used',False) for r in rows),
  fallback_alerts=sum(r.get('fallback_used',False) and r['prediction'] is True for r in rows),
  fallback_unknown=sum(r.get('fallback_used',False) and r['prediction'] is None for r in rows),
  geometry_added_alerts=sum(r.get('fusion_reason')=='ADD_GEOMETRY_WARNING_RESEARCH_ONLY' for r in rows),
  fallback_missed_hazards=sum(r.get('fallback_used',False) and r['gt_hazard'] and r['prediction'] is not True for r in rows),
  fallback_false_alarms=sum(r.get('fallback_used',False) and not r['gt_hazard'] and r['prediction'] is True for r in rows),
  fallback_latency_ms={p:float(np.percentile([r['engine_ms'] for r in rows if r.get('fallback_used',False)],n)) if any(r.get('fallback_used',False) for r in rows) else None for p,n in [('p50',50),('p95',95),('p99',99)]})


def main():
 p=argparse.ArgumentParser(description=__doc__);p.add_argument('--research-mode',action='store_true',help='Required explicit opt-in; geometry remains offline, never device audio');p.add_argument('--root',type=Path,required=True);p.add_argument('--output',type=Path,required=True);a=p.parse_args();
 if not a.research_mode: p.error('--research-mode is required for the geometry comparison')
 a.output.mkdir(parents=True,exist_ok=False)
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
   for version in VERSIONS:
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
     kin=state['engine'].compute(scene,now,frame_id=key) if version=='B0' else state['engine'].compute(scene,now,frame_id=key,measurement_timestamp=t,measurement_timestamp_basis='BLENDER_SCENE_TIME')
     decision=state['budget'].coordinate(scene,kin)
     health.finish(ticket,decision)
    decision=health.output()
    observed=decision.threat_level in ('WARNING','CRITICAL')
    prediction_flag=True if observed else False if decision.threat_level=='SAFE' else None
    status=decision.threat_level
    b1_level=decision.threat_level
    b1_prediction=prediction_flag
    geometry_status='NOT_EVALUATED';geometry_reason='NOT_EVALUATED';geometry_prediction=None;fallback=False;fusion_reason='B1_ONLY'
    if version not in ('B0','B1'):
     history=state.setdefault('geometry_history',[])
     history.append((t,center.copy()))
     if len(history)>config.MOTION_HISTORY_LEN: history.pop(0)
     if split=='PREDICTED_EVIDENCE' or not metadata['geometry_applicable'] or len(history)<3:
      geometry_status='UNAVAILABLE'
      geometry_reason='UNVERIFIED_PREDICTED_3D_BOUNDS' if split=='PREDICTED_EVIDENCE' else 'LOSS_OF_SUPPORT_NOT_AABB' if not metadata['geometry_applicable'] else 'INSUFFICIENT_GEOMETRY_HISTORY'
     else:
      error=[.15]*3 if version in ('G3_BOUNDED_GEOMETRY_ONLY','B3_BOUNDED_INTEGRATED') else [0]*3; v_error=[.04]*3 if version in ('G3_BOUNDED_GEOMETRY_ONLY','B3_BOUNDED_INTEGRATED') else [0]*3
      # Estimate all velocity components from the same supplied pose history;
      # never give geometry an instantaneous oracle-velocity advantage at frame 0.
      ht=np.array([p[0]-history[0][0] for p in history]); hp=np.array([p[1] for p in history])
      dt=ht-ht.mean(); estimated_v=np.sum(dt[:,None]*(hp-hp.mean(axis=0)),axis=0)/float(dt@dt)
      geom=swept_aabb(metadata['body_min_m'],metadata['body_max_m'],(center-size/2).tolist(),(center+size/2).tolist(),estimated_v.tolist(),metadata['prediction_horizon_s'],error,v_error,metadata['parameter_provenance'])
      geometry_status=geom['status'];geometry_reason='SYNTHETIC_DECLARED_GEOMETRY_ASSUMPTIONS'
     geometry_prediction=geometry_status=='POSSIBLE_INTERSECTION' if geometry_status!='UNAVAILABLE' else None
     if version.startswith('G'):
      prediction_flag=geometry_prediction;status=geometry_status;fusion_reason='GEOMETRY_ONLY_COMPARISON'
     else:
      status,fallback,fusion_reason=fuse_research(b1_level,geometry_status)
      prediction_flag=True if status in ('CRITICAL','WARNING') else False if status=='SAFE' else None
      if b1_level=='CRITICAL': assert status=='CRITICAL'
      if geometry_status=='UNAVAILABLE': assert prediction_flag is b1_prediction
    elapsed=(time.perf_counter_ns()-start)/1e6
    rows.append(dict(split=split,version=version,case_id=metadata['case_id'],scenario=metadata['scenario'],time_s=t,gt_event_s=event,gt_hazard=truth,prediction=prediction_flag,status=status,engine_ms=elapsed,detector_ms=detector_ms,model_total_ms=prediction.latency_ms["total"] if split=="PREDICTED_EVIDENCE" else None,
     b1_threat=b1_level,b1_prediction=b1_prediction,geometry_status=geometry_status,geometry_reason=geometry_reason,
     geometry_prediction=geometry_prediction,geometry_available=geometry_status not in ('NOT_EVALUATED','UNAVAILABLE'),
     fallback_used=fallback,fusion_reason=fusion_reason,
     interpretation='OFFLINE_RESEARCH_ONLY; integrated variants add evidence; production budget/audio unchanged'))
    if version=='B1' and kin is not None: evidence.extend(dict(split=split,case_id=metadata['case_id'],evidence=x) for x in kin.hazard_evidence.values())
  print(metadata['case_id'],flush=True)
 summary={split:{version:stats([r for r in rows if r['split']==split and r['version']==version]) for version in VERSIONS} for split in ('GT_EVIDENCE','PREDICTED_EVIDENCE')}
 # Stable microbenchmark isolates the policy from ORT, rendering and file I/O.
 from hazard_assessment import classify
 samples=[]
 for i in range(10000):
  start=time.perf_counter_ns();classify(260,.8,'OBSTACLE','CLOSING');samples.append((time.perf_counter_ns()-start)/1e6)
 result=dict(data_kind='SYNTHETIC_BLENDER_RESEARCH_ONLY',baseline='b944851',source_commit=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip(),
  comparison_definitions={'B0':'actual b944851 core','B1':'corrected production core',
   'G2_GEOMETRY_ONLY':'legacy B2 semantics, geometry replaces the prediction; not integrated ablation',
   'G3_BOUNDED_GEOMETRY_ONLY':'legacy B3 semantics, bounded geometry replaces prediction; not integrated ablation',
   'B2_INTEGRATED':'B1 union geometry WARNING; negative geometry preserves B1; unavailable falls back exactly to B1',
   'B3_BOUNDED_INTEGRATED':'B1 union bounded geometry WARNING; same conservative fallback',
   'preserved_original_results':'reports/HE-007/evaluation/results.json at 46e404c, unchanged; old B2/B3 are geometry-only'},
  research_mode=True, summary=summary,rows=rows,model_inference=inference,evidence=evidence,
  policy_only_latency_ms={p:float(np.percentile(samples,n)) for p,n in [('p50',50),('p95',95),('p99',99)]},
  warning_lead_time_definition='per positive frame with a warning: oracle event minus current frame time, not independent scene samples',
  exclusions='Predicted geometry unavailable: no validated monocular 3D extent/intrinsic uncertainty. No GT dimensions leaked into predicted evidence. Unavailable not counted as correct negatives.',
  execution_profile='CONTROLLED_RESEARCH raw model + real detector + kinematics + budget + health output; production model-approval gate not bypassed in application; no audio/device output from this benchmark',
  parameters=dict(position_error_m=[.15]*3,velocity_error_m_s=[.04]*3,provenance='Fixed synthetic uncertainty box, not native calibration; declared before results'),
  manifest={p.relative_to(a.root).as_posix():hashlib.sha256(p.read_bytes()).hexdigest() for p in a.root.rglob('*') if p.is_file()})
 (a.output/'results.json').write_text(json.dumps(result,indent=2,allow_nan=False)+'\n')
if __name__=='__main__': main()
