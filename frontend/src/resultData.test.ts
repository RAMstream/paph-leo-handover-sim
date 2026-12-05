import { describe, expect, it } from 'vitest'
import { interval, measure, percent, selectRows, selectStats, type CaseRow, type Stat } from './resultData'

function row(scenario: string, users: number, policy: string, status = 'succeeded', variant = 'main'): CaseRow {
  return {scenario_id:scenario, terminal_count:users, policy_id:policy, case_id:`${scenario}-${variant}`, status, variant, seed:17, timing_status:status, error:status==='failed'?'unavailable_case':null}
}
const overall: Stat = {scope:'overall',scenario_id:null,policy_id:'risk',baseline_id:'nominal',variant:'main',baseline_variant:'main',metric:'critical_loss',expected_n:1,n:1,failed_pairs:0,failed_case_pairs:0,undefined_pairs:0,absolute_diff:0,absolute_ci:[0,0],relative_diff:null,relative_ci:null}
const local = {...overall, scope:'scenario',scenario_id:'rain'}
describe('published paired intervals',()=>{
  it('does not attach an overall CI to an unestimated population subset, or mix in an unrelated variant',()=>{
    const rows = [row('rain',8,'risk'),row('rain',8,'nominal'),row('clear',32,'risk'),row('clear',32,'nominal'),row('rain',32,'nominal','failed','no-overlap')]
    const stats=[overall,local]
    expect(selectStats(stats,rows,'','8','critical_loss')).toEqual([])
    expect(selectStats(stats,rows,'rain','8','critical_loss')).toEqual([local])
    expect(selectStats(stats,rows,'rain','32','critical_loss')).toEqual([])
    expect(selectRows(rows,'rain','32').map(r=>[r.variant,r.status])).toEqual([['no-overlap','failed']])
  })
  it('keeps an undefined relative change distinct from an exactly zero difference or CI endpoint',()=>{
    expect(percent(overall.relative_diff)).toBe('未定义')
    expect(interval(overall.relative_ci,100,'%')).toBe('未定义')
    expect(interval(overall.absolute_ci)).toBe('[0, 0]')
    expect(interval([-.005,0],100,'%')).toBe('[-0.5, 0]%')
    expect(measure(undefined)).toBe('未定义')
  })
})
