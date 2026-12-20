"""Derive first-warning and scenario counts from saved real benchmark decisions."""
import argparse
import hashlib
import json
from pathlib import Path
import statistics


def summarize(data):
    output={}
    for split in ('GT_EVIDENCE','PREDICTED_EVIDENCE'):
        output[split]={}
        for version in data['summary'][split]:
            rows=[r for r in data['rows'] if r['split']==split and r['version']==version]
            cases=[]
            for name in sorted({r['scenario'] for r in rows}):
                group=[r for r in rows if r['scenario']==name]
                event=group[0]['gt_event_s']
                alerts=[r for r in group if r['prediction'] is True]
                first=min(alerts,key=lambda r:r['time_s']) if alerts else None
                lead=event-first['time_s'] if event is not None and first else None
                adjusted=lead-(first['engine_ms']+first['detector_ms']+(first['model_total_ms'] or 0))/1000 if lead is not None else None
                cases.append(dict(scenario=name,event_s=event,alert_in_supplied_window=bool(alerts),
                    all_unavailable=all(r['prediction'] is None for r in group),
                    first_warning_lead_s=lead,measured_stage_adjusted_first_lead_s=adjusted))
            lead=[r['first_warning_lead_s'] for r in cases if r['first_warning_lead_s'] is not None]
            adjusted=[r['measured_stage_adjusted_first_lead_s'] for r in cases if r['measured_stage_adjusted_first_lead_s'] is not None]
            output[split][version]=dict(positive_scenarios=sum(r['event_s'] is not None for r in cases),
                unwarned_positive_scenarios=sum(r['event_s'] is not None and not r['alert_in_supplied_window'] for r in cases),
                false_alarm_scenarios=sum(r['event_s'] is None and r['alert_in_supplied_window'] for r in cases),
                all_unavailable_scenarios=sum(r['all_unavailable'] for r in cases),
                first_warning_lead_s_median=statistics.median(lead) if lead else None,
                first_warning_lead_s_min=min(lead) if lead else None,
                stage_adjusted_first_lead_s_min=min(adjusted) if adjusted else None,scenarios=cases)
    output['definition']='First warning in six supplied frames (0..1 s); BVH future event horizon 3 s. Negative lead retained. Not a paced live camera/audio trial. Unknown frames never count as correct negatives.'
    return output


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--results',type=Path,required=True)
    p.add_argument('--output',type=Path,required=True)
    a=p.parse_args()
    output=summarize(json.loads(a.results.read_text(encoding='utf-8')))
    output['evaluation_sha256']=hashlib.sha256(a.results.read_bytes()).hexdigest()
    a.output.write_text(json.dumps(output,indent=2,allow_nan=False)+'\n',encoding='utf-8')


if __name__=='__main__': main()
