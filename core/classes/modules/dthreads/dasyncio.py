import asyncio
import contextvars
import threading
from core.classes.modules.dthreads.dthread import DaemonThreadPoolExecutor
import core.definition as dfn
from typing import TYPE_CHECKING, Any, Callable, Optional, Union, Coroutine

if TYPE_CHECKING:
    from core.loader import Loader


class DAsyncio:

    def __init__(self, loader: 'Loader'):
        self.ctx = loader
        self.logs = loader.Logs
        self._iolevel = loader.ServiceLogging.ASYNCI_LEVEL
        self.__version = '1.0'

        self.running_iotasks: list[dfn.DTask] = self.ctx.Settings.RUNNING_ASYNC_TASKS
        self.running_iothreads: list[dfn.MThread] = self.ctx.Settings.RUNNING_ASYNC_THREADS

    def garbage_collector_tasks(self):
        """Methode qui supprime les tasks asyncio
        qui ont finis leurs job.
        """
        _dtasks = self.running_iotasks.copy()

        for _dtask in _dtasks:
            _task = _dtask.task
            try:
                if _task.cancelled() or _task.done():
                    self.running_iotasks.remove(_dtask)
                    self.logs.log(self._iolevel,
                                  '[IO TASK REMOVED] %s has been removed!',
                                  _task.get_name())
            except asyncio.exceptions.CancelledError as cerr:
                self.logs.log(self._iolevel,
                              '[IO TASK CANCELLED ERROR] %s (%s) CancelledError reached!',
                              _task.get_name(), cerr)

    def create_task(self,
                    func: Callable[..., Coroutine[Any, Any, Any]],
                    *args,
                    task_name: Optional[str] = None,
                    run_once: bool = False,
                    task_flag: bool = False) -> dfn.DTask:

        task_event: Optional[asyncio.Event] = None
        largs = list(args)
        if task_flag:
            task_event = asyncio.Event()
            if task_event:
                task_event.set()
                largs.insert(0, task_event)
        
        _task = self.__create_asynctask(func(*tuple(largs)),
                                        async_name=task_name,
                                        run_once=run_once)

        _dtask = dfn.DTask(_task, task_event)
        self.running_iotasks.append(_dtask)

        return _dtask

    def create_safe_task(self, func: Coroutine[Any, Any, Any], *,
                         async_name: str | None = None,
                         run_once: bool = False
                         ) -> dfn.DTask:
        """Create a new asynchrone and store it into running_iotasks variable
        WARNING: Use this is you are sure that the func will be stopped.
        Args:
            func (Callable): The function you want to call in asynchrone way
            async_name (str, optional): The task name. Defaults to None.
            run_once (bool, optional): If true the task will be run once. Defaults to False.

        Returns:
            dfn.DTask: The DTask Object
        """
        name = func.__name__ if async_name is None else async_name
        self.ctx.Settings.TASKS_CTX.set(name)
        io_ctx = contextvars.copy_context()

        if run_once:
            for task in asyncio.all_tasks():
                if task.get_name().lower() == name.lower():
                    for _t in self.running_iotasks:
                        if _t.task is task:
                            self.logs.log(self._iolevel, 'Task name found: %s', task.get_name())
                            return _t

        _task = asyncio.create_task(func, name=name)
        _task.add_done_callback(self.__asynctask_done, context=io_ctx)

        _dtask = dfn.DTask(_task, None)
        self.running_iotasks.append(_dtask)

        self.logs.log(self._iolevel, '[IO SAFE TASK CREATE] Name: %s', _task.get_name())
        return _dtask

    async def create_io_thread(self, func: Callable[..., object], *args,
                               thread_name: str = '', run_once: bool = False,
                               thread_flag: bool = False
                               ) -> Optional[Any]:
        """Run threads via asyncio.

        Args:
            func (Callable[..., Any]): The blocking IO function
            thread_name (str): The thread name
            run_once (bool, optional): If it should be run once.. Defaults to False.
            thread_flag (bool, optional): If you are using a endless loop, use the threading Event object. Defaults to False.

        Returns:
            Any: The final result of the blocking IO function
        """
        _name = thread_name if thread_name else func.__name__
        self.ctx.Settings.TASKS_CTX.set(_name)
        io_ctx = contextvars.copy_context()

        if run_once:
            for iothread in self.running_iothreads:
                _thread = iothread.thread_obj
                if _name.lower() == iothread.name.lower():
                    self.logs.debug('[IO THREAD RUNNING] ID: %s | NAME: %s', _thread.native_id, _thread.name)
                    return None

        executor = DaemonThreadPoolExecutor(max_workers=1,
                                            thread_name=_name,
                                            thread_name_prefix=_name,
                                            daemon=True)
        loop = asyncio.get_event_loop()
        largs = list(args)
        thread_event: Optional[threading.Event] = None
        if thread_flag:
            thread_event = threading.Event()
            if thread_event:
                thread_event.set()
                largs.insert(0, thread_event)

        future = loop.run_in_executor(executor, func, *tuple(largs))
        future.add_done_callback(self.__asynctask_done, context=io_ctx)
        _thread = executor.thread
        _thread.name = executor.thread_name

        id_obj = self.ctx.Definition.MThread(
            name=_name,
            thread_id=_thread.native_id,
            thread_event=thread_event,
            thread_obj=_thread,
            executor=executor,
            future=future)

        self.running_iothreads.append(id_obj)
        self.logs.debug('[IO THREAD START] ID: %s | NAME: %s | WORKERS: %s',
                        _thread.native_id, _thread.name, executor._max_workers)
        result = await future

        if future.done():
            self.logs.debug('[IO THREAD SHUTDOWN] ID: %s | NAME: %s | WORKERS: %s',
                            executor.thread.native_id, executor.thread.name,
                            executor._max_workers)
            executor.shutdown()

        self.running_iothreads.remove(id_obj)
        self.logs.debug('[IO THREAD REMOVED] ID: %s | NAME: %s | WORKERS: %s',
                            executor.thread.native_id, executor.thread.name,
                            executor._max_workers)
        return result

    async def stop_all_tasks(self) -> None:
        self.logs.log(self._iolevel, "==> Closing all IO TASKS!")

        try:
            _tasks = list(self.running_iotasks)
            self.running_iotasks.clear()
        except Exception as e:
            self.logs.error("[IO TASKS] copy impossible of running_iotasks: %r", e)
            return

        # 1. Release events loop
        for _dtask in _tasks:
            try:
                if _dtask.event is not None:
                    _dtask.event.clear()
            except Exception as e:
                self.logs.log(self._iolevel,
                              "[IO TASK] Error on event %s: %r",
                              _dtask.task.get_name(), e)

        # 2. Cancel all tasks
        for _dtask in _tasks:
            try:
                if not _dtask.task.done():
                    _dtask.task.cancel()
            except Exception as e:
                self.logs.log(self._iolevel,
                              "[IO TASK] Impossible to cancel %s: %r",
                              _dtask.task.get_name(), e)

        # 3. Wait for all tasks with 5 secondes timeout
        pending = [d.task for d in _tasks if not d.task.done()]
        if pending:
            try:
                _, still_pending = await asyncio.wait(pending, timeout=5)
                for _t in still_pending:
                    self.logs.log(self._iolevel,
                                  "[IO TASK] %s did not respond to cancel",
                                  _t.get_name())
            except asyncio.CancelledError:
                self.logs.error("[IO TASKS] Tasks cancelled by caller")
            except Exception as e:
                self.logs.error("[IO TASKS] Error when waiting the tasks: %r", e)

        # 4. Retrieve results and exceptions to avoid warnings
        for _dtask in _tasks:
            try:
                _t = _dtask.task
                if not _t.done():
                    self.logs.log(self._iolevel,
                                  "[IO TASK] %s still active after stop",
                                  _t.get_name())
                elif _t.cancelled():
                    self.logs.log(self._iolevel,
                                  "[IO TASK] %s cancelled",
                                  _t.get_name())
                else:
                    exc = _t.exception()
                    if exc is not None:
                        self.logs.log(self._iolevel,
                                      "[IO TASK CRASH] %s : %r",
                                      _t.get_name(), exc)
            except Exception as e:
                self.logs.log(self._iolevel,
                              "[IO TASK] Error when reading the result: %r",
                              e)

    def __create_asynctask(self, func: Coroutine[Any, Any, Any], *,
                           async_name: str | None = None,
                           run_once: bool = False) -> asyncio.Task:
        """Create a new asynchrone and store it into running_iotasks variable

        Args:
            func (Callable): The function you want to call in asynchrone way
            async_name (str, optional): The task name. Defaults to None.
            run_once (bool, optional): If true the task will be run once. Defaults to False.

        Returns:
            asyncio.Task: The Task
        """
        name = func.__name__ if async_name is None else async_name
        self.ctx.Settings.TASKS_CTX.set(name)
        io_ctx = contextvars.copy_context()

        if run_once:
            for task in asyncio.all_tasks():
                if task.get_name().lower() == name.lower():
                    return task

        task = asyncio.create_task(func, name=name)
        task.add_done_callback(self.__asynctask_done, context=io_ctx)
        self.logs.log(self._iolevel, '[IO TASK CREATE] Name: %s', task.get_name())
        return task

    def __asynctask_done(self,
                         task: Union[asyncio.Task, asyncio.Future],
                         context: Optional[dict[str, Any]] = None
                         ) -> None:
        """Log task when done

        Args:
            task (asyncio.Task): The Asyncio Task callback
        """
        _context = context
        task_name = self.ctx.Settings.TASKS_CTX.get()
        task_or_future = "Task"
        try:

            if task.cancelled():
                self.logs.log(self._iolevel, '[IO TASK CANCELLED] %s %s cancelled!',
                              task_or_future, task_name)
                return None

            if task.exception():
                self.logs.error('[IO TASK CRASHED] %s %s failed with exception: %s',
                                task_or_future, task_name, task.exception())
            else:
                self.logs.log(self._iolevel, '[IO TASK COMPLETED] %s %s completed successfully.',
                              task_or_future, task_name)
        except asyncio.CancelledError as ce:
            self.logs.log(self._iolevel, '[IO TASK CRASHED] %s %s terminated with cancelled error. %s',
                          task_or_future, task_name, ce, exc_info=True)
        except asyncio.InvalidStateError as ie:
            self.logs.log(self._iolevel, '[IO TASK CRASHED] %s %s terminated with invalid state error. %s',
                          task_or_future, task_name, ie)

    @property
    def total_iotasks(self) -> int:
        return len(self.running_iotasks)

    @property
    def total_iothreads(self) -> int:
        return len(self.running_iothreads)

    @property
    def version(self) -> str:
        return self.__version
