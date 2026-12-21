import sys, tempfile
sys.path.insert(0,'.'); sys.path.insert(0,'tests')
from test_core import make_app, run, tool_texts
asks=[("usage","how many tokens have you used today"),("usage","what have I spent on calls today"),
      ("context","how full is your context"),("context","what's in my context")]
for kind,text in asks:
    d=tempfile.mkdtemp()
    app,srv=make_app(d,{"front":[{"tool_calls":[("work_state",{"kind":kind})]},{"content":"Here it is."}],"worker":[]})
    run(app.handle({"text":text,"message_id":1}))
    said=[b for k,b in app.tg.sent if k=="text"]
    print("ASK:",repr(text),"| model requests:",len(srv.requests))
    for t in tool_texts(srv): print("  TOOL->MODEL:",repr(t)[:300])
    print("  HE SEES:",repr(said[-1] if said else None)[:300])
    srv.stop()
