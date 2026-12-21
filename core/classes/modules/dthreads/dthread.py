import concurrent.futures
import threading
import weakref
import inspect
from typing import TYPE_CHECKING, Callable
from core.definition import DThread

if TYPE_CHECKING:
    from core.loader import Loader

class DaemonThreadPoolExecutor(concurrent.futures.ThreadPoolExecutor):

    def __init__(self, max_workers: int = 1,
              thread_name: str = '', thread_name_prefix: str = '',
              initializer = None, initargs= (), daemon: bool = True):
        super().__init__(max_workers, thread_name_prefix, initializer, initargs)
        self.daemon = daemon
        self._thread_name: str = thread_name
        self._thread_obj: threading.Thread

    @property
    def thread_name(self) -> str:
        return self._thread_name

    @property
    def thread(self) -> threading.Thread:
        return self._thread_obj

    def _adjust_thread_count(self):
        if len(self._threads) < self._max_workers:
            def weakref_cb(_, q=self._work_queue):
                q.put(None)

            t = threading.Thread(
                name=self.thread_name,
                target=concurrent.futures.thread._worker,
                args=(
                    weakref.ref(self, weakref_cb), 
                    self._work_queue,
                    self._initializer,
                    self._initargs
                ),
                daemon=self.daemon
            )
            self._thread_obj = t
            self._threads.add(t)
            concurrent.futures.thread._threads_queues[t] = self._work_queue
            t.start()

            # On empêche Python d'attendre ce thread à la fermeture globale
            # en le retirant du dictionnaire interne de threading
            if hasattr(threading, "_shutdown_locks"):
                # Pour les versions récentes de Python
                pass

class DefThread:

    def __init__(self, loader: 'Loader'):
        
        self.ctx = loader
        self.logs = loader.Logs
        self.running_threads = loader.Settings.RUNNING_THREADS

    def create_thread(self, func: Callable[..., object], *args, run_once: bool = False, daemon: bool = True) -> None:
        """Create a new thread and store it into running_threads variable
        The created thread must always start with a "event: threading.Event" parameter otherwise it will fail.

        Args:
            func (Callable[..., object]): The function you will run in a thread
            run_once (bool, optional): If true, this will never run the same function twice. Defaults to False.
            daemon (bool, optional): Run in Daemon if True. Defaults to True.
        """
        try:
            def custom_hook(_args: threading.ExceptHookArgs) -> None:
                __thread = _args.thread
                if __thread is not None:
                    __name = __thread.name
                    __id = __thread.ident
                    if isinstance(_args.exc_value, TypeError):
                        self.logs.error("You must add 'event' as first argument to your thread function '%s-%s'",
                                        __name, __id)
                        return None

                    self.logs.error('Thread failed: %s (%s) %s-%s',
                                    _args.exc_value,
                                    type(_args.exc_value),
                                    __name, __id)
                return None

            _check_event_param = inspect.signature(func).parameters
            _event_param = list(_check_event_param.keys())
            if 'event' not in _event_param:
                self.logs.error('[THREAD V2 ERROR] You must add an "event: threading.Event" parameter to your function')
                del _check_event_param, _event_param
                return None

            threading.excepthook = custom_hook
            _event = threading.Event()
            _event.set() # set the flag to true
            _name = func.__name__
            _init_args = [_event]
            _init_args.extend(list(args))
            _final_args = tuple(_init_args)

            # Clean unused threads first
            self.ctx.Base.garbage_collector_thread()

            if run_once:
                for thread in self.running_threads:
                    if thread.thread.name == _name:
                        return None

            _thread = threading.Thread(target=func, args=_final_args, name=_name, daemon=daemon)
            _thread.start()

            self.running_threads.append(DThread(_thread, _event))
            self.logs.debug('[THREAD V2 START] ID: %s | NAME: %s | #THREADS: %s',
                            _thread.ident, _thread.name, len(threading.enumerate()))

        except Exception as err:
            self.logs.error('General Error: %s', err, exc_info=True)

    def get_thread(self, thread_name: str) -> DThread | None:
        """Check if the thread is still running! using the is_alive method of Threads.

        Args:
            thread_name (str): The thread name

        Returns:
            bool: True if is alive
        """
        for _dthread in self.running_threads:
            thread = _dthread.thread
            if thread.name.lower() == thread_name.lower():
                return _dthread

        return None

    def is_thread_exist(self, thread_name: str) -> bool:
        """Check if the thread exist in the local var (running_threads)

        Args:
            thread_name (str): The thread name

        Returns:
            bool: True if the thread exist
        """
        for _dthread in self.running_threads:
            thread = _dthread.thread
            if thread.name.lower() == thread_name.lower():
                    return True

        return False

    def stop_all_threads(self) -> None:
        self.logs.debug("===================>>>[THREAD V2 CLEANING] Closing all Threads")
        _dthreads = self.running_threads.copy()
        for _dthread in _dthreads:
            _thread = _dthread.thread
            _event = _dthread.event

            # Set the flag to false
            _event.clear()
            self.logs.debug("[THREAD V2 STOP] ID: %s | NAME: %s | LIVE: %s",
                            _thread.ident, _thread.name, 'Yes' if _thread.is_alive() else 'No')
            _thread.join(timeout=5)
            self.running_threads.remove(_dthread)

        del _dthreads
