"""Compact and canonical date ranges must select the same records and export the same scores."""
import asyncio
from io import BytesIO

from openpyxl import load_workbook

from test_loa_score_consistency import db, add_scores, statistics, user


def test_dates(db):
    add_scores(db, '2026-09')
    manager = user(db, 2)

    def scores(start, end):
        data = statistics.pr_ranking_payload(db, manager, start, end, 'overall', None, 'score', '', 1, 20, 1)
        assert (data['start_date'], data['end_date']) == ('2026-09-01', '2026-09-30')
        return [data['rows'][0][k] for k in ('recognition_score', 'deduction_score', 'attendance_score', 'total_score')]

    assert scores('2026-09-01', '2026-09-30') == scores('20260901', '20260930')

    async def exported(start, end):
        response = statistics.export_pr_rankings(start, end, db=db, user=manager, attraction_id=1)
        assert '2026-09-01_2026-09-30' in response.headers['content-disposition']
        data = b''.join([part async for part in response.body_iterator])
        workbook = load_workbook(BytesIO(data), read_only=True)
        try:
            return list(workbook.active.values)
        finally:
            workbook.close()

    assert asyncio.run(exported('2026-09-01', '2026-09-30')) == asyncio.run(exported('20260901', '20260930'))
