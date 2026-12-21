"""HE-008 actual production PCM replay. Synthetic upstream evidence, not detector accuracy.

A0 loads exact base sources; isolated-bus taps copy values without changing PCM.
All four variants use identical input/timestamp/seed/health traces.
"""
import argparse
import csv
import gzip
import hashlib
import json
import math
from pathlib import Path
import subprocess
import sys
import time
import types
import numpy as np
from auditory_budget import AuditoryBudgetManager
from audio_synth import SpatialAudioEngine
from hazard_assessment import classify,evidence_for,hazard_type
from system_health import SystemHealth
from auditory_schedule import WarningCadence
from test_pipeline import _he001_obstacle,_he001_detection,_he001_kinematics

BASE='4a6d8d8ab7458b47aa9c1d8e044c24a03ce06b01'
VARIANTS=('A0','A1','A2','A3')


def load_base(name,path,instrument=False):
    manifest=json.loads(Path('tests/fixtures/he008/a0-manifest.json').read_text())
    raw=(Path('tests/fixtures/he008')/(path+'.txt')).read_bytes()
    if manifest['base']!=BASE or hashlib.sha256(raw).hexdigest()!=manifest['files'][path]: raise ValueError('A0 snapshot integrity failure')
    code=raw.decode('utf-8')
    if instrument:
        code=code.replace('        state = self._state\n', '        self._he008_bus_l.fill(0);self._he008_bus_r.fill(0)\n        state = self._state\n',1)
        code=code.replace('            combined = fault_signal + earcon_signal', '            self._he008_bus_l=np.tanh(fault_signal*.891);self._he008_bus_r=self._he008_bus_l.copy()\n            combined = fault_signal + earcon_signal',1)
        code=code.replace('        # ── 9. Cộng earcon overlay ──', '        bus_gain=10.0**(config.PEAK_LIMITER_THRESHOLD_DBFS/20.0)\n        self._he008_bus_l=np.tanh(ch_l/bus_gain)*bus_gain;self._he008_bus_r=np.tanh(ch_r/bus_gain)*bus_gain\n        # ── 9. Cộng earcon overlay ──',1)
    module=types.ModuleType(name);sys.modules[name]=module
    exec(compile(code,BASE+':'+path,'exec'),module.__dict__)
    return module


def scene_from(frame):
    pairs=[]
    for c in frame['candidates']:
        d=math.nan if c['distance_cm'] is None else c['distance_cm']
        t=math.inf if c['ttc_s']=='INF' else c['ttc_s']
        o=_he001_obstacle(c['id'],d,t,c['pan'],c['proximity'],c.get('uncertainty',.1),mode=c['mode'])[0]
        pairs.append((o,t))
    scene=_he001_detection([o for o,_ in pairs],scene_range=pairs[0][0].dist_cm if pairs else 250)
    kin=_he001_kinematics(pairs,frame['at'])
    for (o,t),c in zip(pairs,frame['candidates']):
        level=classify(o.dist_cm,t,hazard_type(o.mode_text),c['motion'])
        kin.obstacle_threats[o.id]=level
        e=evidence_for(o,frame['at'],t,0 if t==math.inf else o.dist_cm/t,c['motion']).to_dict()
        e['measurement_timestamp_s']=frame['source_at'];e['measurement_timestamp_basis']='SYNTHETIC_INDEPENDENT_SOURCE_CLOCK'
        if c['verified']:
            e['calibration_trust']='VERIFIED';e['evidence_status']='CURRENT';e['motion_uncertainty']='VERIFIED_BOUNDED';e['uncertainty_provenance']='STIPULATED_SYNTHETIC_REFERENCE_ONLY'
            e['reason_codes'].append('STIPULATED_SYNTHETIC_RESEARCH_EVIDENCE_NOT_MODEL_APPROVAL')
        kin.hazard_evidence[o.id]=e
    return scene,kin


def pulses(mask,rate):
    indexes=np.flatnonzero(mask)
    return indexes[np.r_[True,np.diff(indexes)>int(.01*rate)]] if len(indexes) else indexes


def longest_silence(signal,category,rate):
    # Non-WARNING frames break a warning silence run; intentional pause/mute excluded.
    zero=(~signal)&(category==1)
    edges=np.diff(np.r_[False,zero,False].astype(np.int8))
    return float(np.max(np.flatnonzero(edges==-1)-np.flatnonzero(edges==1))/rate) if zero.any() else 0.0


def quantiles(values):
    return dict(count=len(values),**{k:float(np.percentile(values,n)) if values else None for k,n in [('p50',50),('p95',95),('p99',99)]},max=max(values) if values else None)


def replay(case,variant,old_budget,old_audio,rows,output):
    rate=44100;block=441;duration=case['duration_s'];size=int(rate*duration)
    clock=[0.0]
    health=SystemHealth(audio_enabled=False,clock=lambda:clock[0])
    budget=old_budget.AuditoryBudgetManager() if variant=='A0' else AuditoryBudgetManager(time_based=variant in ('A1','A3'))
    audio=old_audio.SpatialAudioEngine(open_stream=False) if variant=='A0' else SpatialAudioEngine(open_stream=False,research_adaptive=variant in ('A2','A3'),clock=lambda:clock[0])
    audio._he008_bus_l=np.zeros(block,np.float32);audio._he008_bus_r=np.zeros(block,np.float32)
    baseline_measure=WarningCadence(rate)
    pcm=np.zeros((size,2),np.float32);bus=np.zeros_like(pcm);categories=np.zeros(size,np.uint8);produced=np.zeros(size,np.bool_)
    frame_index=0;generation=None;key=0;prior_target=0;switches=0;prior_critical=None;critical=[];first_hazard=None
    paused=muted=False;earcons=set();restarted=set();render_times=[];decision_times=[];host_latencies=[]
    for start in range(0,size,block):
        now=start/rate;clock[0]=now
        pause=any(a<=now<b for a,b in case.get('pause',[]));mute=any(a<=now<b for a,b in case.get('mute',[]))
        if pause!=paused: health.set_paused(pause);paused=pause
        if mute!=muted: health.set_muted(mute);muted=mute
        for at in case.get('restart',[]):
            if now>=at and at not in restarted:
                restarted.add(at);generation=None;health.set_paused(True);health.set_paused(False)
                audio=old_audio.SpatialAudioEngine(open_stream=False) if variant=='A0' else SpatialAudioEngine(open_stream=False,research_adaptive=variant in ('A2','A3'),clock=lambda:clock[0])
                audio._he008_bus_l=np.zeros(block,np.float32);audio._he008_bus_r=np.zeros(block,np.float32)
                baseline_measure=WarningCadence(rate)
        accepted_at=None
        while frame_index<len(case['frames']) and case['frames'][frame_index]['at']<=now+1e-9:
            frame=case['frames'][frame_index];frame_index+=1;key+=1
            if paused: continue
            if not health.camera_frame(key,frame['at'],visible=frame['visible']): continue
            ticket=health.begin(key,frame['at'])
            if ticket is None: continue
            if generation!=ticket.generation:
                budget=old_budget.AuditoryBudgetManager() if variant=='A0' else AuditoryBudgetManager(time_based=variant in ('A1','A3'));generation=ticket.generation
            scene,kin=scene_from(frame)
            before=time.perf_counter_ns();decision=budget.coordinate(scene,kin);decision_times.append((time.perf_counter_ns()-before)/1e6)
            if health.finish(ticket,decision): accepted_at=time.perf_counter_ns()
        decision=health.output()
        audio.update_state(decision)
        for i,event in enumerate(case.get('earcons',[])):
            if now>=event['at'] and i not in earcons:
                audio.play_earcon(event['kind']);earcons.add(i)
        category=2 if decision.is_active and decision.threat_level=='CRITICAL' else 4 if decision.sensor_fault else 1 if decision.is_active else 0
        identity=decision.active_obstacle_id if decision.is_active else 0
        target_changed=bool(prior_target and identity and prior_target!=identity)
        if target_changed: switches+=1
        if identity: prior_target=identity
        if category in (1,2) and first_hazard is None: first_hazard=start
        episode=(identity,category) if category==2 else None
        if episode is not None and episode!=prior_critical: critical.append(start)
        prior_critical=episode
        stalled=any(a<=now<b for a,b in case.get('stalled_output',[]))
        if not stalled:
            produced[start:start+block]=True
            before=time.perf_counter_ns();audio._audio_callback(pcm[start:start+block],block,None,None)
            render_times.append((time.perf_counter_ns()-before)/1e6)
            if accepted_at is not None and category==2: host_latencies.append((time.perf_counter_ns()-accepted_at)/1e6)
            bus[start:start+block,0]=audio._he008_bus_l if variant=='A0' else audio._bus_l[:block]
            bus[start:start+block,1]=audio._he008_bus_r if variant=='A0' else audio._bus_r[:block]
            if variant=='A0': baseline_measure.record(pcm[start:start+block,0],pcm[start:start+block,1],bus[start:start+block,0],bus[start:start+block,1],category)
        categories[start:start+block]=category
        legacy_interval=audio.get_current_beep_interval()
        if category==4: legacy_interval=.35
        if not math.isfinite(legacy_interval): legacy_interval=None
        metric=audio.cadence.telemetry() if variant!='A0' else dict(baseline_interval_s=legacy_interval,scheduled_interval_s=legacy_interval,scheduling_reason='LEGACY_BASELINE',safety_override_reason='CRITICAL' if category==2 else 'FAULT' if category==4 else 'NONE',occupancy=baseline_measure.telemetry()['occupancy'])
        if start%(rate//10)==0 or target_changed or (critical and critical[-1]==start):
            rows.append(dict(case=case['id'],split=case['split'],variant=variant,monotonic_timestamp_s=now,track_id=identity,selected_hazard=identity,
                physical_threat=decision.threat_level,evidence_status=decision.evidence_state,**metric,
                alert_onset_s=now if target_changed or (critical and critical[-1]==start) or first_hazard==start else None,pcm_onset_s=None,onset_measurement='POST_RENDER_PCM_SCAN',output_stalled=stalled,audio_generation=len(restarted)))
    magnitude=np.max(np.abs(pcm),axis=1);bus_magnitude=np.max(np.abs(bus),axis=1)
    masks={name:(bus_magnitude>1e-4)&(categories==c) for name,c in [('warning',1),('critical',2),('fault',4)]}
    masks['total']=magnitude>1e-4
    # Gaps with no produced PCM are unknown output, not fabricated digital silence.
    observed=np.flatnonzero(produced)
    warning_onsets=observed[pulses(masks['warning'][produced],rate)];critical_onsets=observed[pulses(masks['critical'][produced],rate)]
    response=[];missed=0
    for at in critical:
        hits=np.flatnonzero(masks['critical'][at:min(size,at+rate//10)])
        if len(hits):response.append(float(hits[0]/rate*1000))
        else:missed+=1
    hazard_hits=np.flatnonzero(masks['warning']|masks['critical'])
    all_onsets=np.sort(np.r_[warning_onsets,critical_onsets])
    for row in rows:
        if row['case']==case['id'] and row['variant']==variant and row['alert_onset_s'] is not None:
            at=row['alert_onset_s'];hits=all_onsets[(all_onsets/rate>=at)&(all_onsets/rate<at+.1)]
            row['pcm_onset_s']=float(hits[0]/rate) if len(hits) else None
    summary=dict(case=case['id'],split=case['split'],variant=variant,duration_s=duration,
        pcm_observed_coverage=float(np.mean(produced)),unproduced_pcm_s=float(np.count_nonzero(~produced)/rate),
        occupancy_denominator="observed production PCM frames; unproduced output is unavailable",
        occupancy_percent={k:100*float(np.mean(v[produced])) for k,v in masks.items()},
        sensitivity_occupancy_percent={str(e):100*float(np.mean(magnitude[produced]>e)) for e in (1e-5,1e-4,1e-3)},
        hazard_alerts_per_minute=(len(warning_onsets)+len(critical_onsets))*60/duration,
        warning_alerts=len(warning_onsets),critical_alerts=len(critical_onsets),target_switches=switches,
        time_to_first_alert_ms=float((hazard_hits[0]-first_hazard)/rate*1000) if len(hazard_hits) and first_hazard is not None else None,
        critical_preemption_pcm_timeline_ms=quantiles(response),missed_critical_scheduler=missed,
        critical_episodes=len(critical),critical_acceptance_to_rendered_block_host_ms=quantiles(host_latencies),
        longest_warning_silence_s=longest_silence(bus_magnitude[produced]>1e-4,categories[produced],rate),
        clipped_samples=int(np.count_nonzero(np.abs(pcm)>=.999)),invalid_samples=int(np.count_nonzero(~np.isfinite(pcm))),
        coordinator_overhead_ms=quantiles(decision_times),renderer_with_measurement_overhead_ms=quantiles(render_times),
        first_pcm_onset_s=float(hazard_hits[0]/rate) if len(hazard_hits) else None,warning_pcm_onsets_s=(warning_onsets/rate).tolist(),critical_pcm_onsets_s=(critical_onsets/rate).tolist(),critical_requested_onsets_s=[v/rate for v in critical],
        pcm_sha256=hashlib.sha256(pcm.tobytes()).hexdigest(),bus_sha256=hashlib.sha256(bus.tobytes()).hexdigest(),
        interpretation='Synthetic upstream accepted-decision replay; health real, PCM production. Timeline latency is virtual; host latency synchronous, not device/wake/DAC latency.')
    if case['id'] in ('sustained_verified_warning','critical_inside_silence'):
        np.savez_compressed(output/(case['id']+'-'+variant+'.npz'),pcm=pcm,bus=bus,category=categories,produced=produced,sample_rate=rate)
    return summary


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--traces',type=Path,default=Path('tests/he008_replay_traces.json'))
    p.add_argument('--output',type=Path,required=True);p.add_argument('--split',choices=['development','held_out','all'],default='all');a=p.parse_args()
    a.output.mkdir(parents=True,exist_ok=False)
    data=json.loads(a.traces.read_text());old_budget=load_base('he008_a0_budget','auditory_budget.py')
    old_audio=load_base('he008_a0_audio','audio_synth.py',True)
    rows=[];summaries=[]
    for case in data['cases']:
        if a.split!='all' and case['split']!=a.split:continue
        for variant in VARIANTS:
            result=replay(case,variant,old_budget,old_audio,rows,a.output);summaries.append(result)
            print(case['id'],variant,'critical_missed',result['missed_critical_scheduler'],'warning_occupancy',round(result['occupancy_percent']['warning'],3),flush=True)
    result=dict(data_kind=data['data_kind'],baseline=BASE,source_commit=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip(),
        traces_sha256=hashlib.sha256(a.traces.read_bytes()).hexdigest(),split=a.split,summaries=summaries,
        variants={'A0':'exact base budget+renderer (bus-copy taps only)','A1':'time hysteresis, baseline cadence','A2':'legacy hysteresis, research adaptive cadence','A3':'time hysteresis + research adaptive cadence'},
        measurement='Normalized stereo either-channel |sample|>1e-4; isolated limited hazard/fault bus, and actual postmix PCM including earcon. Pulse onset requires >10ms absence to ignore zero crossings. Total full-trace occupancy W=duration; configured render window W=5s is separately logged, zero padded at startup.',
        conditions='Windows host, synchronous virtual-time replay; backpressure trace suspends output80ms, native partial writes separately tested; no device/cognitive claims. Baseline taps allocate bus copies only in benchmark.',
        parameter_record='reports/HE-008/development-plan.json',workspace_source_sha256={p:hashlib.sha256(Path(p).read_bytes()).hexdigest() for p in ('auditory_budget.py','audio_synth.py','auditory_schedule.py','config.py','system_health.py','hazard_assessment.py','benchmark_audio_budget.py')},code_diff_sha256=hashlib.sha256(subprocess.check_output(['git','diff','--','*.py'])).hexdigest())
    (a.output/'results.json').write_text(json.dumps(result,indent=2,allow_nan=False)+'\n',encoding='utf-8')
    with gzip.open(a.output/'scheduling.jsonl.gz','wt',encoding='utf-8') as f:
        for row in rows:f.write(json.dumps(row,allow_nan=False)+'\n')
    with (a.output/'summary.csv').open('w',newline='',encoding='utf-8') as f:
        fields=['case','split','variant','hazard_alerts_per_minute','target_switches','time_to_first_alert_ms','longest_warning_silence_s','missed_critical_scheduler','clipped_samples','invalid_samples']
        w=csv.DictWriter(f,fields,extrasaction='ignore');w.writeheader();w.writerows(summaries)


if __name__=='__main__':main()
