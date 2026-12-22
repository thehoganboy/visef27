import copy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock,patch
from types import SimpleNamespace
import cv2
import numpy as np
import jsonschema
from physical_capture import annotate,validate_session
from validate_near_capture import validate
from benchmark_physical_roi import evaluate
from annotate_physical_capture import confirmed_reference
from reproduce_he009_r1 import orientation_case,oracle

ORIGINAL=Path(__file__).parent/'fixtures/he009'
ORIENTED=Path(__file__).parent/'fixtures/he009_r1'


class PhysicalIntegrityR1Tests(unittest.TestCase):
    def test_asymmetric_four_rotations_pixels_and_roi_medians(self):
        with tempfile.TemporaryDirectory() as t:
            for angle in (0,90,180,270):
                with self.subTest(angle=angle):
                    r=orientation_case(Path(t),angle)
                    self.assertTrue(r['passed'],r)
                    self.assertEqual(r['actual_median'],{0:90.,90:116.,180:102.,270:111.}[angle])

    def test_no_source_or_annotation_mutation(self):
        labels=json.loads((ORIENTED/'annotations.json').read_text());original=copy.deepcopy(labels)
        before={p:hashlib.sha256(p.read_bytes()).hexdigest() for p in ORIENTED.rglob('*') if p.is_file()}
        originals=[cv2.imread(str(ORIENTED/f'synthetic-{i}/rgb.png')) for i in range(4)]
        class Adapter:
            identity='SYNTHETIC_ORACLE'
            index=0
            def infer(self,image):
                source=originals[self.index];angle=(0,90,180,270)[self.index];self.index+=1
                h,w=source.shape[:2];y,x=np.indices((h,w))
                # Independent CameraAnalyzer/Bitmap clockwise pixel convention.
                if angle==0:ox,oy=x,y
                elif angle==90:ox,oy=h-1-y,x
                elif angle==180:ox,oy=w-1-x,h-1-y
                else:ox,oy=y,w-1-x
                expected=np.empty((w,h,3) if angle%180 else (h,w,3),source.dtype)
                expected[oy,ox]=source
                np.testing.assert_array_equal(image,expected)
                d,m=oracle(image)
                return SimpleNamespace(depth_cm=d,validity=m,measurement_basis='OPTICAL_AXIS_DEPTH',latency_ms={})
        report=evaluate(annotate(ORIENTED,labels),ORIENTED,Adapter())
        self.assertEqual(report['summary']['valid'],4)
        self.assertEqual(labels,original)
        self.assertEqual(before,{p:hashlib.sha256(p.read_bytes()).hexdigest() for p in before})
        for p in ORIGINAL.rglob('*'):
            if p.is_file() and (p.name=='rgb.png' or p.name=='annotations.json'):
                self.assertEqual(p.read_bytes(),(ORIENTED/p.relative_to(ORIGINAL)).read_bytes())

    def test_validity_mask_is_mapped_to_original_roi(self):
        index=annotate(ORIENTED,json.loads((ORIENTED/'annotations.json').read_text()))
        original_mask=np.zeros((48,64),bool);original_mask[10,10]=True
        class Adapter:
            identity='SYNTHETIC_SINGLE_VALID_PIXEL'
            angles=iter((0,90,180,270))
            def infer(self,image):
                angle=next(self.angles)
                return SimpleNamespace(depth_cm=np.full(image.shape[:2],100.),validity=np.rot90(original_mask,-angle//90),
                    measurement_basis='OPTICAL_AXIS_DEPTH',latency_ms={})
        result=evaluate(index,ORIENTED,Adapter())
        for row in result['rows']:
            self.assertEqual(row['prediction_cm'],100.)
            self.assertEqual(row['roi_pixel_coverage'],1/400)

    def test_missing_invalid_orientation_does_not_initialize_or_infer(self):
        labels=json.loads((ORIGINAL/'annotations.json').read_text())
        index=annotate(ORIGINAL,labels);factory=Mock(side_effect=AssertionError('Must not initialize'))
        result=evaluate(index,ORIGINAL,adapter_factory=factory)
        self.assertEqual(result['status'],'NOT_RUN');self.assertNotIn('summary',result);factory.assert_not_called()
        # A mutable index cannot override missing hashed session orientation.
        for row in index['records']:row['image_metadata']['rotation_degrees']=90
        result=evaluate(index,ORIGINAL,adapter_factory=factory);factory.assert_not_called()
        for value in (None,True,-90,45,'90',float('nan'),float('inf')):
            unlinked=copy.deepcopy(index);unlinked.pop('session_manifest');unlinked['records']=unlinked['records'][:1]
            unlinked['records'][0]['image_metadata']={'rotation_degrees':value}
            self.assertEqual(evaluate(unlinked,ORIGINAL,adapter_factory=factory)['status'],'NOT_RUN')
        factory.assert_not_called()

    def test_linked_metadata_wins_and_ios_up_is_not_connection_rotation(self):
        labels=json.loads((ORIENTED/'annotations.json').read_text());index=annotate(ORIENTED,labels)
        index['records']=index['records'][:1];index['records'][0]['image_metadata']['rotation_degrees']=270
        class Adapter:
            identity='SYNTHETIC_ORACLE'
            def infer(self,image):return SimpleNamespace(depth_cm=np.ones(image.shape[:2])*50,validity=np.ones(image.shape[:2],bool),measurement_basis='OPTICAL_AXIS_DEPTH',latency_ms={})
        result=evaluate(index,ORIENTED,Adapter());self.assertEqual(result['rows'][0]['rotation_degrees'],0)
        self.assertEqual(result['rows'][0]['orientation_source'],'HASHED_SESSION_EVIDENCE')
        index.pop('session_manifest');index['records'][0]['image_metadata']={'orientation':'buffer up; camera connection orientation recorded'}
        result=evaluate(index,ORIENTED,Adapter());self.assertEqual(result['rows'][0]['rotation_degrees'],0)
        self.assertEqual(result['backend'],'DESKTOP_PYTHON_B0')
        index['records'][0]['image_metadata']['rotation_degrees']=90
        self.assertEqual(evaluate(index,ORIENTED,adapter_factory=Mock())['status'],'NOT_RUN')

    def test_required_explicit_ground_truth_and_no_uncertainty_method_defaults(self):
        labels=json.loads((ORIGINAL/'annotations.json').read_text())[:1]
        for field in ('reference_cm','uncertainty_cm','instrument','camera_reference','measurement_basis'):
            rows=copy.deepcopy(labels);rows[0].pop(field)
            with self.subTest(field=field),self.assertRaises((ValueError,KeyError,jsonschema.ValidationError)):annotate(ORIGINAL,rows)
        for value in (None,True,0,-1,float('nan'),float('inf')):
            rows=copy.deepcopy(labels);rows[0]['reference_cm']=value
            with self.subTest(value=value),self.assertRaises((ValueError,jsonschema.ValidationError)):annotate(ORIGINAL,rows)
        rows=copy.deepcopy(labels);rows[0]['reference_cm']=42
        self.assertEqual(annotate(ORIGINAL,rows)['records'][0]['reference_cm'],42)

    def test_gui_hint_requires_explicit_confirmation(self):
        def replies(*values):
            iterator=iter(values);return lambda prompt:next(iterator)
        self.assertEqual(confirmed_reference(40,replies('','YES')),40)
        self.assertEqual(confirmed_reference(40,replies('42')),42)
        for hint,answers in ((40,('','')),(None,('',)),(40,('nan',)),(40,('-1',))):
            with self.assertRaises(ValueError):confirmed_reference(hint,replies(*answers))

    def test_zero_records_preserve_reasons_no_model_or_accuracy(self):
        session=validate_session(ORIGINAL)
        annotations=[dict(sample_id=s['sample_id'],status='UNMEASURABLE',reason='SYNTHETIC_MEASUREMENT_FAILURE') for s in session['samples']]
        for annotations in (annotations,[]):
            index=annotate(ORIGINAL,annotations)
            self.assertEqual(index['records'],[]);self.assertEqual(len(index['unavailable_records']),4)
            with tempfile.TemporaryDirectory() as t:
                p=Path(t)/'index.json';p.write_text(json.dumps(index));index=json.loads(p.read_text());validate(index,ORIGINAL)
            factory=Mock(side_effect=AssertionError('Zero records must not load model'))
            result=evaluate(index,ORIGINAL,adapter_factory=factory)
            self.assertEqual(result['status'],'NO_VALID_MEASUREMENTS');factory.assert_not_called()
            for name in ('summary','by_group','latency_ms','model_identity'):self.assertNotIn(name,result)
        bad=copy.deepcopy(index);bad['unavailable_records']=[]
        with self.assertRaises(jsonschema.ValidationError):validate(bad,ORIGINAL)
        bad=copy.deepcopy(index);bad['data_kind']='REAL_PHYSICAL_ROI'
        with self.assertRaises(ValueError):validate(bad,ORIGINAL)

    def test_empty_cli_does_not_construct_model(self):
        from benchmark_physical_roi import main
        index=annotate(ORIGINAL,[])
        with tempfile.TemporaryDirectory() as t:
            path=Path(t)/'empty.json';output=Path(t)/'result.json';path.write_text(json.dumps(index))
            with patch('sys.argv',['benchmark_physical_roi.py','--index',str(path),'--root',str(ORIGINAL),'--output',str(output)]),patch('benchmark_physical_roi.ResearchAdapter') as model:
                main();model.assert_not_called()
            report=json.loads(output.read_text());self.assertEqual(report['status'],'NO_VALID_MEASUREMENTS');self.assertNotIn('summary',report)


if __name__=='__main__':unittest.main()
