"""12 月 28 日现场的 39 岗模板，只含岗位配置。"""
from copy import deepcopy

from app.rotation.engine import DEFAULT_LINES


def onsite_lines():
    lines = deepcopy(DEFAULT_LINES)
    by_id = {line['id']: line for line in lines}
    by_id['D1']['posts'] = [
        {'name': '河马池'}, {'name': '铁马出口', 'seven': 4}, {'name': '迎宾协助'},
        {'name': '下客1'}, {'name': '下客2'},
    ]
    by_id['D2']['posts'] = [
        {'name': '河马池'}, {'name': '单人截流'}, {'name': '铁马B'}, {'name': '铁马A'},
    ]
    return lines
