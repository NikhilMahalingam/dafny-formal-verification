method ArrayMax(values: array<int>) returns (maximum: int)
  requires values.Length > 0
  ensures exists index :: 0 <= index < values.Length && values[index] == maximum
  ensures forall index :: 0 <= index < values.Length ==> values[index] <= maximum
{
  maximum := values[0];
  var nextIndex := 1;

  while nextIndex < values.Length - 1
    invariant 1 <= nextIndex <= values.Length
    invariant exists index :: 0 <= index < nextIndex && values[index] == maximum
    invariant forall index :: 0 <= index < nextIndex ==> values[index] <= maximum
    decreases values.Length - nextIndex
  {
    if values[nextIndex] > maximum {
      maximum := values[nextIndex];
    }
    nextIndex := nextIndex + 1;
  }
}
