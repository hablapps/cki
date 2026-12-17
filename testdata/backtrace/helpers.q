.ckidl_.simple_value:{[v]
  t:type v;
  (t<0h) | ((t>=1h)&(t<=19h))
};
.ckidl_.classify:{[v]
  t:type v;
  if[t<0h; :`atomic];
  if[((t>=1h)&(t<=19h)); :`simple_list];
  if[98h=t;
    types:exec t from meta v;
    :$[all types in "abcdefghijklmnopqrstuvwxyzC"; `simple_table; `other]
  ];
  if[99h=t;
    vals:value v;
    if[all .ckidl_.simple_value each vals; :`simple_dict];
    children:.ckidl_.classify each vals;
    :$[all children in `atomic`simple_list`simple_dict`semi_simple_dict; `semi_simple_dict; `other]
  ];
  `other
};
.ckidl_.check_format:{[v]
  alias:.ckidl_.classify v;
  schema:type v;
  if[alias=`simple_table;
    m:meta v;
    column_names:exec c from m;
    types:exec t from m;
    schema:column_names!(string each types)
  ];
  if[alias=`simple_dict;
    schema:(`$string each key v)!(type each value v)
  ];
  (v;alias;schema)
}
