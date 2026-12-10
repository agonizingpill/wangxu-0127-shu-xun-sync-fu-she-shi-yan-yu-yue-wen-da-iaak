# 请求字段和参照关系

- `beam` 读取 station, energy，关联 无外部记录。示例请求 `{"ref": "beam-7", "station": "B7", "energy": 840}`。
- `policy` 读取 beam_key, edition, active，关联 beams。示例请求 `{"ref": "policy-7", "beam_key": "beam-7", "edition": 3, "active": true, "beams": "beam-7"}`。
- `team` 读取 team, policy_key, allowed，关联 policies。示例请求 `{"ref": "team-7", "team": "氢谱组", "policy_key": "policy-7", "allowed": true, "policies": "policy-7"}`。
- `proposal` 读取 team_key, beam_key, hours，关联 teams, beams。示例请求 `{"ref": "proposal-7", "team_key": "team-7", "beam_key": "beam-7", "hours": 6, "teams": "team-7", "beams": "beam-7"}`。
- `answer` 读取 proposal_key, evidence, cited，关联 proposals。示例请求 `{"ref": "answer-7", "proposal_key": "proposal-7", "evidence": "P7-3", "cited": true, "proposals": "proposal-7"}`。
- `schedule` 读取 beam, windows, window_hours，关联 beams，按推荐分排出窗口。示例请求 `{"beam": "beam-7", "windows": 2, "window_hours": 6}`。
- `inspect-schedule` 读取 beam，返回当前有效排班。示例请求 `{"beam": "beam-7"}`。
- `checkin` 读取 proposal，为已排入的提案签到。示例请求 `{"proposal": "proposal-7"}`。

排班语义：一窗两个半窗槽，一组长测占整窗，两组各一次短测可同窗（同组不可）。推荐分是申请时数占窗长的百分比，只取决于比值，窗口与时数同步翻倍时推荐次序和入选提案不变。能排满就排满：长测优先占整窗，短测优先与同半窗空位配对。撤权记录生效后，该组未签到的提案退出排班，已签到的仍占原时段，空位留空不回填；签到幂等，重试不重复占时。
