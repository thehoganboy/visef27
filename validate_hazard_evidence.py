"""Validate actual host pipeline telemetry; no fabricated records or native SDK claim."""
import argparse
import json
from pathlib import Path
import xml.etree.ElementTree as ET
import jsonschema


def records(text):
    for line in text.splitlines():
        marker='[HE007_EVIDENCE] '
        if marker in line:
            yield json.loads(line.split(marker,1)[1])


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--python-log',type=Path,required=True)
    p.add_argument('--swift-log',type=Path,required=True)
    p.add_argument('--android-xml',type=Path,required=True)
    p.add_argument('--output',type=Path,required=True)
    a=p.parse_args()
    schema=json.loads(Path('models/hazard-evidence.schema.json').read_text())
    data={'Python':list(records(a.python_log.read_text(encoding='utf-8'))),
          'Swift':list(records(a.swift_log.read_text(encoding='utf-8'))),
          'Kotlin':list(records(ET.parse(a.android_xml).getroot().findtext('system-out','')))}
    for platform,rows in data.items():
        if len(rows)!=3: raise ValueError(f'{platform}: expected actual drop-off/overhead/saturation records, got {len(rows)}')
        for row in rows:
            json.dumps(row,allow_nan=False)
            jsonschema.validate(row,schema)
            if row['calibration_trust']!='UNVERIFIED': raise ValueError('Unexpected calibration promotion')
        if {r['hazard_type'] for r in rows}!={'DROP_OFF','OVERHEAD','SATURATION'}: raise ValueError('Missing mode')
        print(platform,': 3 actual detector -> kinematics -> health -> budget -> PCM records validated')
    a.output.write_text(json.dumps(data,indent=2,allow_nan=False)+'\n',encoding='utf-8')


if __name__=='__main__': main()
