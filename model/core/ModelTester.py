"""
This module contains the ModelTester class.
The ModelTester class in charge of automatically test a model.
"""
from model.core.AbinDebugger import Debugger, AbinDebugger, InfluencePath
from types import FunctionType, ModuleType, TracebackType
from typing import Tuple, TypeVar, Type, Union, Optional, Any, List
import logger as AbinLogging
import config as DebugController
import utils
from enum import Enum

class Behavior(Enum):
   """ This class represents an enumeration of the currently
   available behaviors; it contains all the behaviors that
   a hypothesis can yield. """
   Improvement = 1
   Worsened = 2
   Same = 3
   Correct = 4
   Undefined = 5
   Valid = 6

Test = Any
PassedTest = TypeVar('PassedTest')
FailedTest = TypeVar('FailedTest')
TestOutcome = Union[PassedTest, FailedTest]
TestResult = Tuple[Test, TestOutcome]
InputArgs = Any
ExpectedOutput = Any
TestCase = Tuple[Test, ExpectedOutput, InputArgs]
TestSuite = List[TestCase]
Observation = List[TestResult]

MODEL_IN_TEST_NAME = 'model_in_test'

class ModelTester():
   """ This class is used to automatically test a model  """
   src_code: str
   target_function: str
   test_suite: TestSuite
   model: Union[ModuleType, None]
   func: Union[FunctionType, None]
   influence_path: InfluencePath
   observation: Observation
   debugger: Debugger
   susp_threshold: int

   def __init__(self, src_code: Union[List[str], str],
               target_function: str,
               test_suite: TestSuite,
               susp_threshold: int = 0,
               debugger: Debugger = AbinDebugger) -> None:
       """ Constructor Method """
       AbinLogging.debugging_logger.debug('Init ModelTester')
       self.src_code = '\n'.join(src_code) if isinstance(src_code, list) else src_code
       self.target_function = target_function
       self.test_suite = test_suite
       self.func = None
       self.model = None
       self.influence_path = []
       self.influence_scores = {}
       self.observation = []
       self.prev_observation = None
       self.debugger = debugger
       self.susp_threshold = susp_threshold

   def __enter__(self) -> Any:
       """ A context manager method is used to initialize
       the defective model/program.

       The candidate source is compiled and executed purely in-memory:
       no temporary file is written to disk and no entry is added to
       `sys.modules`, so concurrent/parallel test runs never collide
       and there is no risk of stale bytecode being reused. """
       AbinLogging.debugging_logger.debug('Entering ModelTester')
       self.model = ModuleType(MODEL_IN_TEST_NAME)
       safe_globals = self.model.__dict__
       try:
           code = compile(self.src_code, f'<{MODEL_IN_TEST_NAME}>', 'exec')
           exec(code, safe_globals, safe_globals)
       except Exception:
           AbinLogging.debugging_logger.exception(
               f'An error ocurred while importing the model {self.model.__name__}'
           )
       else:
           try:
               self.func = getattr(self.model, self.target_function, None)
           except Exception:
               AbinLogging.debugging_logger.exception(
               f'An error ocurred while accesing the target function {self.target_function}'
               )
       finally:
           return self

   def __exit__(self, exc_tp: Type, exc_value: BaseException,
                exc_traceback: TracebackType) -> Optional[bool]:
       """ Context manager method to ignore/consume all the exceptions.

       This method is used to void a raising exception that occurred
       during the execution of the class methods.

       :param exc_tp: Type of the raised exception.
       :type  exc_tp: Type
       :param exc_value: The raised exception object.
       :type  exc_value: BaseException
       :param exc_traceback: The trace-back object of the exception.
       :type  exc_traceback: TracebackType
       :rtype: bool
       """
       AbinLogging.debugging_logger.debug('Exiting ModelTester')

       if exc_tp is not None:
           from traceback import format_exc
           AbinLogging.debugging_logger.warning(f"""
               An error ocurred during the model test.
               {exc_tp}:{exc_value}
               Unable to continue the test of the hypothesis model: {self.model.__name__}
               """
           )
           AbinLogging.debugging_logger.debug(f"""
               <== Exception Traceback ==>
               """
           )
           AbinLogging.debugging_logger.debug(f"{format_exc()}")
       return True  # Ignore exception, if any

   def model_testing(self, check_consistency: bool = False) -> Tuple[Observation, InfluencePath]:
       """ This method, returns an observation of the executed test cases and an influence path.

       This method test all the test cases against the provided model.
       Also, it feeds a debugger that relies on the statistical analysis
       of the observed events during the execution of the test cases
       to automatically detect the most suspicious LOC that may hold the defect.

       :param check_consistency: A control variable to enter
       to the check_result_consistency method.
       :type  check_consistency: bool
       :rtype: Tuple[Observation, InfluencePath]
       """
       new_observation: Observation = [('UndefinedTest', FailedTest) for i in range(len(self.test_suite))]
       test_result: ExpectedOutput
       debugger: Debugger = self.debugger(susp_threshold=self.susp_threshold)
       AbinLogging.debugging_logger.info(f"Starting Model Testing...")
       for i, test_case, expected_output, *input_args in self.test_suite.itertuples():
           AbinLogging.debugging_logger.info(f"Testing {test_case}...")
           try:
               # Armed *before* the tracer is on: creating a threading.Timer runs
               # Python code (Thread.__init__ -> WeakSet.add ...), and anything
               # traced inside `with debugger` is recorded as coverage. The
               # candidate filter matches functions by name only, so a target
               # named `add` (or start/wait/run...) would pick up those stdlib
               # lines as bogus bug candidates.
               utils.start_test_timer(DebugController.TEST_TIMEOUT)
               with debugger:
                   if self.func is None:
                       raise ImportError(f"""
                           Failed to import the given function {self.target_function} from the model {self.model.__name__}.
                           Please check that the given parameter 'func' correspond to a function in the model.
                           """
                       )
                   test_result = self.func(*input_args)
                   AbinLogging.debugging_logger.debug(f"""
                       test_result == expected_output
                       {str(test_result)} == {str(expected_output)}?
                       """
                   )
                   try:
                       # Compare the typed values directly (expected_output
                       # is coerced from its raw CSV string by
                       # coerce_expected_output()), not their str()
                       # representations: str()-comparison is both
                       # incorrect (1.0 != "1") and formatting-fragile for
                       # sequences ("[1,2,3]" != "[1, 2, 3]" even though
                       # the underlying values are equal).
                       test_passed = bool(test_result == expected_output)
                   except Exception:
                       test_passed = False
                   if test_passed:
                       new_observation[i] = (test_case, PassedTest)
                   else:
                       new_observation[i] = (test_case, FailedTest)
                       raise AssertionError(f"""
                           The result and the expected output are not equal.
                           Result: {test_result}
                           Expected: {expected_output}
                           """
                       )
           finally:
               # Guaranteed to run even if the debugger's __exit__ decides
               # to re-raise (e.g. an internal tracer error): otherwise the
               # timer armed above keeps running in the background and
               # can fire mid-way through a later, unrelated test.
               utils.cancel_test_timer()

           if check_consistency and new_observation[i][1] == FailedTest:
               AbinLogging.debugging_logger.debug('check_consistency')
               is_consistent_ = self.check_result_consistency(new_observation[i], i)
               if not is_consistent_:
                   AbinLogging.debugging_logger.debug('break for test inconsistency')
                   break

       AbinLogging.debugging_logger.info(f"Model Test Finished...")
       utils.cancel_test_timer() # Make sure no timeout timer is left armed.
       self.observation = new_observation
       if not self.are_all_test_pass():
           self.influence_path = debugger.get_influence_path(self.model, self.func)
           self.influence_scores = debugger.influence_scores
       return (self.observation, self.influence_path)

   def run_test(self, input_args) -> ExpectedOutput:
       """ Dummy method for futher implementations """
       return self.func(*input_args)

   def check_result_consistency(self,
                           curr_test_result: TestResult,
                           test_case_id: int) -> bool:
       """ This method checks the consistency of two test cases.

       This method checks the consistency of the current test case
       against the same test case observed in a previous observation.

       :param curr_test_result: Current test case.
       :type  curr_test_result: TestResult
       :param test_case_id: Current test case identifier.
       :type  test_case_id: int
       :rtype: bool
       """
       if self.prev_observation is None:
           return True # It cannot check consistency if there are no previous observations
       prev_test_result = self.prev_observation[test_case_id]
       if (prev_test_result[1] == PassedTest
           and curr_test_result[1] == FailedTest):
           AbinLogging.debugging_logger.info(f"""
               The current test{test_case_id + 1} result is inconsistent with the previous test{test_case_id + 1} result.
               Previous Result: {prev_test_result}
               Current Result: {curr_test_result}
               """
           )
           return False

       return True

   def are_all_test_pass(self) -> bool:
       """ This method checks if the whole test suite's outcome is PassedTest
       :rtype: bool
       """
       return FailedTest not in map(lambda x: x[1], self.observation)

   @property
   def model_src(self) -> List[str]:
       """ This property represents the src code of the model.
       The model is represented by a list where each element is
       a statement of the model in cuestion.
       :rtype: List[str]
       """
       return self.src_code.splitlines()
