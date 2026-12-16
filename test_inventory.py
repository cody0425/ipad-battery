from scripts import fetch_jamf as f
from unittest.mock import Mock, patch
import os
now=f.dt.datetime.now(f.UTC)
def test(mode, expected, target='', hours=5, pending=None, allowed=True, prev=None, error=False):
    j=Mock()
    j.get.return_value={'mobile_device_history':{'management_commands':{'pending':pending}}}
    if error: j.get.side_effect=f.urllib.error.HTTPError('mock',403,'Forbidden',{},None)
    j.member_ids.return_value=['1'] if allowed else []
    d={'mobileDeviceId':'1','general':{'lastInventoryUpdateDate':f.iso(now-f.dt.timedelta(hours=hours))}}
    with patch.dict(os.environ,INVENTORY_MODE=mode,TEST_DEVICE_ID=target):
        out=f.request_inventory(j,[d],prev or {},now)
    assert j.post.call_count==expected
    if expected: j.post.assert_called_once_with('/JSSResource/mobiledevicecommands/command/UpdateInventory/id/1',raw=True)
    return out
test('off',0,pending=[])
test('check',0,'1',pending=[])
test('single',0,'2',pending=[])
test('single',1,'1',hours=1,pending=[])
test('auto',0,hours=1,pending=[])
test('auto',0,pending=[{}])
test('auto',0,pending=[],allowed=False)
test('auto',0,error=True)
test('auto',0)
saved=test('auto',1,pending=[])
test('auto',0,pending=[],prev={'inventoryRequests':saved})
print('11 checks passed')
