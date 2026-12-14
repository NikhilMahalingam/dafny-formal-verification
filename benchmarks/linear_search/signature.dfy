method LinearSearch(values: array<int>, target: int) returns (index: int)
  ensures index != -1 ==> 0 <= index < values.Length && values[index] == target
  ensures index == -1 ==> forall position ::
    0 <= position < values.Length ==> values[position] != target
