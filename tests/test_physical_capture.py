import copy
import json
from pathlib import Path
import tempfile
import unittest
import zipfile
from types import SimpleNamespace
import cv2
import numpy as np
import jsonschema
from physical_capture import digest,validate_session,annotate,import_session
from validate_near_capture import validate
from benchmark_physical_roi import evaluate,grouped_split

FIXTURE=Path(__file__).parent/'fixtures/he009_r1'


class PhysicalCaptureTests(unittest.TestCase):
    def test_available_depth_frame_and_dimensions(self):
        import shutil
        with tempfile.TemporaryDirectory() as t:
            root=Path(t)/'session';shutil.copytree(FIXTURE,root)
            manifest=root/'manifest.json';s=json.loads(manifest.read_text());sample=s['samples'][0]
            evidence=next(a for a in sample['artifacts'] if a['role']=='evidence');p=root/evidence['path'];e=json.loads(p.read_text());e['inference']['status']='AVAILABLE'
            p.write_text(json.dumps(e));evidence.update(sha256=digest(p),bytes=p.stat().st_size)
            raw=root/'synthetic-0/raw.json';body=dict(frame_id=1,generation_id=0,width=2,height=2,values=[1,2,3,4])
            artifact=dict(role='raw_disparity',path='synthetic-0/raw.json',frame_id=1,generation_id=0)
            sample['artifacts'].append(artifact)
            def save():
                raw.write_text(json.dumps(body));artifact.update(sha256=digest(raw),bytes=raw.stat().st_size);manifest.write_text(json.dumps(s))
            save();validate_session(root)
            body['frame_id']=2;save()
            with self.assertRaises(ValueError):validate_session(root)
            body.update(frame_id=1,width=0,height=0,values=[]);save()
            with self.assertRaises(ValueError):validate_session(root)

    def test_shared_synthetic_session_annotation_metrics(self):
        session=validate_session(FIXTURE)
        self.assertEqual(session['data_kind'],'SYNTHETIC_CAPTURE')
        index=annotate(FIXTURE,json.loads((FIXTURE/'annotations.json').read_text()))
        self.assertEqual(index['data_kind'],'SYNTHETIC_PHYSICAL_ROI')
        class Adapter:
            identity='SYNTHETIC_ORACLE_NOT_A_MODEL'
            def infer(self,bgr):
                cm=np.full(bgr.shape[:2],50.)
                return SimpleNamespace(depth_cm=cm,validity=np.ones(cm.shape,bool),measurement_basis='OPTICAL_AXIS_DEPTH',latency_ms={})
        result=evaluate(index,FIXTURE,Adapter())
        json.dumps(result,allow_nan=False)
        self.assertEqual(result['summary']['valid'],4)
        self.assertEqual(result['summary']['mae_cm'],10)
        self.assertEqual(result['summary']['bias_cm'],10)
        self.assertEqual(result['summary']['near_as_far'],4)
        self.assertEqual(result['split_status'],'SCENE_GEOMETRY_CONTENT_DISJOINT')
        from export_capture_imu import packet_for
        from replay_imu_geometry import replay
        availability=replay(packet_for(FIXTURE,'synthetic-0'))
        self.assertEqual(availability['geometry_coverage'],0)
        self.assertNotIn('SAFE',availability['alignment']['status'])
        index['data_kind']='REAL_PHYSICAL_ROI'
        with self.assertRaises(ValueError):validate(index,FIXTURE)

    def test_corruption_cross_frame_and_interrupted_capture(self):
        import shutil
        for mode in ('hash','depth_frame','rgb_shape','imu_epoch','incomplete'):
            with self.subTest(mode=mode),tempfile.TemporaryDirectory() as t:
                root=Path(t)/'session';shutil.copytree(FIXTURE,root)
                path=root/'manifest.json';s=json.loads(path.read_text());sample=s['samples'][0]
                if mode=='incomplete':sample['status']='REQUESTED';sample['artifacts']=[]
                elif mode=='hash':(root/sample['artifacts'][0]['path']).write_bytes(b'corrupt')
                else:
                    a=next(a for a in sample['artifacts'] if a['role']=='evidence');p=root/a['path'];e=json.loads(p.read_text())
                    if mode=='depth_frame':e['frame_id']+=1
                    elif mode=='rgb_shape':e['image']['size']=[999,999]
                    else:e['imu']['sample_generation']+=1
                    p.write_text(json.dumps(e));a['bytes']=p.stat().st_size;a['sha256']=digest(p)
                path.write_text(json.dumps(s))
                if mode=='incomplete':
                    self.assertEqual(validate_session(root)['samples'][0]['status'],'REQUESTED')
                    self.assertEqual(annotate(root,[])['records'],[])
                else:
                    with self.assertRaises(ValueError):validate_session(root)

    def test_invalid_roi_measurement_and_basis(self):
        annotations=json.loads((FIXTURE/'annotations.json').read_text())
        for patch in [dict(roi=[0,0,10000,10]),dict(measured_pixel=[63,47]),dict(reference_cm=-1),dict(reference_cm=float('nan')),
                      dict(uncertainty_cm=100),dict(measurement_basis='RAY_DISTANCE'),dict(instrument='')]:
            rows=copy.deepcopy(annotations);rows[0].update(patch)
            with self.subTest(patch=patch),self.assertRaises((ValueError,jsonschema.ValidationError)):
                annotate(FIXTURE,rows)

    def test_import_no_overwrite_and_zip_escape(self):
        with tempfile.TemporaryDirectory() as t:
            root=Path(t);archive=root/'ok.zip'
            with zipfile.ZipFile(archive,'w') as z:
                for p in FIXTURE.rglob('*'):
                    if p.is_file():z.write(p,p.relative_to(FIXTURE))
            self.assertEqual(import_session(archive,root/'import')['session_id'],'HE009-R1-SYNTHETIC-ORIENTATION')
            with self.assertRaises(FileExistsError):import_session(archive,root/'import')
            with zipfile.ZipFile(root/'bad.zip','w') as z:z.writestr('../escape','x')
            with self.assertRaises(ValueError):import_session(root/'bad.zip',root/'bad')

    def test_connected_groups_and_invalid_predictions_retained(self):
        rows=[dict(scene_id='s1',geometry_id='g1',sha256='a'),dict(scene_id='s2',geometry_id='g1',sha256='b'),
              dict(scene_id='s2',geometry_id='g2',sha256='c'),dict(scene_id='s3',geometry_id='g3',sha256='d')]
        split,_=grouped_split(rows);self.assertEqual(len(set(split[:3])),1);self.assertNotEqual(split[0],split[3])
        index=annotate(FIXTURE,json.loads((FIXTURE/'annotations.json').read_text()))
        class Invalid:
            identity='SYNTHETIC_INVALID_ORACLE'
            def infer(self,bgr):raise RuntimeError('injected unavailable')
        result=evaluate(index,FIXTURE,Invalid())
        self.assertEqual(result['summary']['coverage'],0);self.assertEqual(len(result['rows']),4)
        partial=annotate(FIXTURE,json.loads((FIXTURE/'annotations.json').read_text())[:1])
        self.assertEqual(len(partial['unavailable_records']),3)
        self.assertEqual(evaluate(partial,FIXTURE,Invalid())['availability']['measurement_fraction'],.25)


if __name__=='__main__':unittest.main()
