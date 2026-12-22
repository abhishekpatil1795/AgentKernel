"""Hosted demo execution loop, co-located for Render's free web-service tier."""
import threading
import logging
from .kernel import claim, execute, finish
from .store import id_

def start_worker(store):
    stop=threading.Event()
    def work():
        worker="hosted-demo-"+id_()[:8]
        while not stop.is_set():
            try:
                task=claim(store,worker,30)
                if not task:
                    stop.wait(3)
                    continue
                try: result=execute(task)
                except (ValueError,RuntimeError): finish(store,task,None,"Mock execution failed")
                else: finish(store,task,result)
            except Exception:
                logging.getLogger("agentkernel.cloud").warning("Worker operation failed; lease will be recovered")
                stop.wait(5)
    thread=threading.Thread(target=work,name="hosted-synthetic-worker",daemon=True)
    thread.start()
    return stop,thread
