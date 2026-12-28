import pytest

from test_supervisor_performance import TestClient, app, login, recognize, SessionLocal, RecognitionRecord
from app.activity_points_models import RecognitionPointsState, ActivityPointsEntry
from app.v2_models import RecognitionReview


@pytest.mark.parametrize('direct',[False,True])
def test_stale_restore_keeps_decision_score_and_ledger(direct):
    with TestClient(app) as c:
        login(c,'CMTEST02' if direct else 'TAGSMTEST01')
        result=recognize(c,recognizer_no='SUPTEST01' if direct else 'GSMTEST01',key='qa-stale-review'+str(direct),self_image=True)
        assert result.status_code==200
        rid=result.json()['record']['id']
        url='/api/reviews' if direct else '/api/supervisor-reviews'
        def act(action, revision=0, note=''):
            return c.post(f'{url}/{rid}', json={'action':action, 'note':note, 'expected_revision':revision})
        login(c,'SUPTEST01' if direct else 'GSMTEST01')
        assert act('reject',note='补交资料').status_code==200
        rejected=next(x for x in c.get(url+'?view=history').json()['items'] if x['id']==rid)
        assert rejected['status']=='rejected'
        login(c,'SUPTEST01' if direct else 'AMTEST01')
        restored = act('restore', rejected['review_revision'])
        assert restored.status_code == 200
        assert act('confirm', 0).status_code == 409
        assert act('confirm', restored.json()['record']['review_revision']).status_code == 200
        with SessionLocal() as db:
            credit=db.get(RecognitionRecord,rid).credited_fraction
        login(c,'SUPTEST01' if direct else 'GSMTEST01')
        stale=act('restore', rejected['review_revision'])
        with SessionLocal() as db:
            row=db.get(RecognitionRecord,rid)
            assert stale.status_code==409 and row.status=='confirmed'
            assert row.credited_fraction == credit and credit > 0
            assert db.get(RecognitionPointsState,rid).applied_points == 1
            assert db.query(ActivityPointsEntry).filter_by(recognition_id=rid).count() == 1
            assert db.query(RecognitionReview).filter_by(recognition_id=rid).count() == 3
