import concurrent.futures
import threading
import weakref
import inspect
from typing import TYPE_CHECKING, Any, Callable
from core.definition import DThread, DTimer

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

class DThreading:
    """The Defender Threading class.
    """

    def __init__(self, loader: 'Loader'):
        
        self.__version = '3.0'

        self.ctx = loader
        self.logs = loader.Logs
        self.running_threads = loader.Settings.RUNNING_THREADS
        self.running_iothreads = loader.Settings.RUNNING_ASYNC_THREADS
        self.running_timers = loader.Settings.RUNNING_TIMERS

        self._thdlevel = loader.ServiceLogging.THREAD_LEVEL

    def create_thread(self, func: Callable[..., object], *args,
                      run_once: bool = False,
                      daemon: bool = True) -> None:
        """Create a new thread and store it into running_threads variable
        The created thread must always start with a "event: threading.Event" parameter otherwise it will fail.

        Args:
            func (Callable[..., object]): The function you will run in a thread
            run_once (bool, optional): If true, this will never run the same function twice. Defaults to False.
            daemon (bool, optional): Run in Daemon if True. Defaults to True.
        """
        v = self.version
        try:
            def custom_hook(_args: threading.ExceptHookArgs) -> None:
                __thread = _args.thread
                if __thread is not None:
                    __name = __thread.name
                    __id = __thread.ident
                    if isinstance(_args.exc_value, TypeError):
                        self.logs.error("v%s You must add 'event' as first argument to your thread function '%s-%s'",
                                        v, __name, __id)
                        return None

                    self.logs.error('Thread v%s failed: %s (%s) %s-%s',
                                    v,
                                    _args.exc_value,
                                    type(_args.exc_value),
                                    __name, __id)
                return None

            _check_event_param = inspect.signature(func).parameters
            _event_param = list(_check_event_param.keys())
            if 'event' not in _event_param:
                self.logs.error('[THREAD v%s ERROR] You must add an "event: threading.Event" parameter to your function',
                                v)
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
            self.garbage_collector_thread()

            if run_once:
                for thread in self.running_threads:
                    if thread.thread.name == _name:
                        return None

            _thread = threading.Thread(target=func, args=_final_args, name=_name, daemon=daemon)
            _thread.start()

            self.running_threads.append(DThread(_thread, _event))
            self.logs.log(self._thdlevel,
                          '[THREAD v%s START] ID: %s | NAME: %s | #THREADS: %s',
                          v, _thread.ident, _thread.name,
                          len(threading.enumerate()))

        except Exception as err:
            self.logs.error('v%s General Error: %s',
                            v, err, exc_info=True)

    def create_timer(self, time_to_wait: float,
                     func: Callable[..., object],
                     **kwargs: Any) -> None:

        try:

            t = threading.Timer(interval=time_to_wait, function=func, kwargs=kwargs)
            t.name = func.__name__
            t.start()

            self.running_timers.append(DTimer(timer=t))

            self.logs.log(self._thdlevel,
                          "-- Timer ID : %s | Running Threads : %s",
                          str(t.ident), len(threading.enumerate()))

            return None

        except AssertionError as ae:
            self.logs.error('Assertion Error -> %s', ae)
            return None

    def garbage_collector_thread(self) -> None:
        """Methode qui supprime les threads qui ont finis leurs job
        """
        try:
            _iothreads = self.running_iothreads.copy()
            _threads = self.running_threads.copy()

            for _dthread in _threads:
                _thread = _dthread.thread
                if not _thread.is_alive():
                    self.running_threads.remove(_dthread)
                    self.logs.log(self._thdlevel,
                                  '[THREAD v%s CLEAN] ID: %s | NAME: %s',
                                  self.version, _thread.native_id, _thread.name)

            for _iothread in _iothreads:
                _iothd = _iothread.thread_obj
                if not _iothd.is_alive():
                    self.running_iothreads.remove(_iothread)
                    _iothread.executor.shutdown()
                    self.logs.log(self._thdlevel,
                                  '[IO THREAD v%s CLEAN] ID: %s | NAME: %s',
                                  self.version,
                                  _iothd.native_id,
                                  _iothd.name)

            _threads_queues = list(concurrent.futures.thread._threads_queues.items())
            if len(_threads_queues) > 0:
                tq: dict[threading.Thread, Any] = dict(concurrent.futures.thread._threads_queues).copy()
                for t, q in tq.items():
                    if not t.is_alive():
                        self.logs.log(self._thdlevel,
                                      'IO Threads in queue to delete: %s (%s)',
                                      t.name, t.native_id)
                        dict(concurrent.futures.thread._threads_queues).pop(t, None)

        except Exception as err:
            self.logs.error('General Error: %s', err, exc_info=True)

    def garbage_collector_timer(self) -> None:
        """Methode qui supprime les timers qui ont finis leurs job
        """
        try:
            _timers = self.running_timers.copy()
            for timer in _timers:
                if not timer.is_alive():
                    # timer.cancel()
                    self.running_timers.remove(timer)
                    self.logs.log(self._thdlevel,
                                  '[TIMER STOP] Timer %s (%s) removed',
                                  timer.name, timer.ident)

        except AssertionError as ae:
            self.logs.error('Assertion Error -> %s', ae)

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

    def thread_count(self, thread_name: str) -> int:
        """This method return the number of existing threads
        currently running or not running

        Args:
            thread_name (str): The name of the thread

        Returns:
            int: Number of threads
        """
        with self.ctx.Settings.THLOCK:
            count = 0
            for _dthread in self.running_threads:
                _thread = _dthread.thread
                if thread_name.lower() == _thread.name.lower():
                    count += 1

            return count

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

    def is_thread_alive(self, thread_name: str) -> bool:
        """Check if the thread is still running! using the is_alive method of Threads.

        Args:
            thread_name (str): The thread name

        Returns:
            bool: True if is alive
        """
        for _dthread in self.running_threads:
            _t = _dthread.thread
            if _t.name.lower() == thread_name.lower():
                if _t.is_alive():
                    return True
                else:
                    return False

        return False

    def stop_all_threads(self) -> None:
        self.logs.log(self._thdlevel,
                      "===================>>>[THREAD V%s CLEANING] Closing all Threads",
                      self.version)
        _dthreads = self.running_threads.copy()
        for _dthread in _dthreads:
            _thread = _dthread.thread
            _event = _dthread.event

            # Set the flag to false
            _event.clear()
            self.logs.log(self._thdlevel,
                          "[THREAD V%s STOP] ID: %s | NAME: %s | LIVE: %s",
                          self.version,
                          _thread.ident,
                          _thread.name, 'Yes' if _thread.is_alive() else 'No')
            _thread.join(timeout=5)
            self.running_threads.remove(_dthread)

        if self.total_threads == 0:
            self.running_threads.clear()
            self.logs.log(self._thdlevel, "All threads have been cleaned")
        else:
            self.logs.error("Threads still available in the local variable: %s", self.running_threads)

        del _dthreads

    def stop_all_timers(self) -> None:

        _timers = self.running_timers.copy()
        _maxloop = 1_000

        # STOP ALL TIMERS
        self.logs.log(self._thdlevel, "=======> Closing all timers!")
        for timer in _timers:
            _security = 0

            # ask for cancellation
            timer.cancel()

            while timer.is_alive():
                self.logs.log(self._thdlevel, '> waiting for %s to close', timer.name)
                timer.cancel()
                _security += 1

                if _security > _maxloop:
                    break

            if timer.is_alive():
                self.running_timers.remove(timer)
                self.logs.log(self._thdlevel,
                            '> Cancelling %s %s',
                            timer.name, timer.native_id)
            else:
                self.logs.error("Impossible to stop the timer: %s (%s)", timer.name, timer.native_id)

        if self.total_timers == 0:
            self.running_timers.clear()
            self.logs.log(self._thdlevel, "All Timers have been cleaned")
        else:
            self.logs.error("Timers still available in the local variable: %s", self.running_timers)

    @property
    def total_threads(self) -> int:
        return len(self.running_threads)

    @property
    def total_timers(self) -> int:
        return len(self.running_timers)

    @property
    def version(self) -> str:
        return self.__version
