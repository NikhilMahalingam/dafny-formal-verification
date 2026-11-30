method LinearSearch(values: array<int>, target: int) returns (index: int)
  ensures index != -1 ==> 0 <= index < values.Length && values[index] == target
  ensures index == -1 ==> forall position ::
    0 <= position < values.Length ==> values[position] != target
{
  var nextIndex := 0;

  while nextIndex < values.Length - 1
    invariant 0 <= nextIndex <= values.Length
    invariant forall position :: 0 <= position < nextIndex ==> values[position] != target
    decreases values.Length - nextIndex
  {
    if values[nextIndex] == target {
      return nextIndex;
    }
    nextIndex := nextIndex + 1;
  }

  return -1;
}
