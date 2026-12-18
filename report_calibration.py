"""Render the saved empirical results without recomputing or selecting methods."""
import argparse
import json
from pathlib import Path


def number(value):
    if isinstance(value,dict):
        return f"[{number(value['lower_cm'])}, {number(value['upper_cm'])})"
    return 'N/A' if value is None else f'{value:.4f}' if isinstance(value,float) else str(value)


def table(headers, rows):
    return '\n'.join(['| '+' | '.join(headers)+' |',
                      '| '+' | '.join(['---']*len(headers))+' |']+
                     ['| '+' | '.join(number(v) for v in row)+' |' for row in rows])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--results',type=Path,required=True)
    args = parser.parse_args()
    results = json.loads((args.results/'results.json').read_text())
    if results['status'] != 'COMPLETED':
        raise ValueError('Only completed empirical results can be rendered')
    sections = ['# Frozen empirical results',
                'All errors/distances are cm; rates are fractions. Quantile intervals are histogram bounds. N/A denotes absent evidence.']
    for title, key in [('NYU held-out','held_out'),('TUM cross-dataset','tum_cross_dataset')]:
        dataset = results[key]
        sections.append('## '+title)
        if dataset.get('status') == 'NOT_RUN':
            sections.append(str(dataset))
            continue
        for label,field in [('Pixel weighted','pixel_weighted'),('Equal scene mean','scene_balanced_mean')]:
            metrics = ['mae_cm','rmse_cm','abs_rel','delta1','signed_bias_cm','median_absolute_error',
                       'p90_absolute_error','p95_absolute_error','valid_rate','outside_knot_rate']
            sections += ['### '+label,table(['Method']+metrics,[[name]+[value[field][m] for m in metrics] for name,value in dataset.items()])]
        rows = []
        for name,value in dataset.items():
            for zone,metrics in zip(('(0,40]','(40,80)','[80,140)','[140,200)','[200,250)','[250,inf)'),value['zones']):
                rows.append([name,zone]+[metrics[m] for m in ('n','mae_cm','positive_error_p95','near_as_far_rate','farther_zone_rate','outside_knot_rate')])
        sections += ['### Distance bins',table(['Method','GT bin','n','MAE','positive error P95','near-as-far','farther zone','clipped'],rows),
                     '### Mapping latency (one full-resolution frame, milliseconds)',
                     table(['Method','P50','P95'],[[name,value['mapping_latency_ms']['p50'],value['mapping_latency_ms']['p95']] for name,value in dataset.items()])]
    (args.results/'tables.md').write_text('\n\n'.join(sections)+'\n',encoding='utf-8')


if __name__ == '__main__':
    main()
