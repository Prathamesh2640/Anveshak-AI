# Semantic cache threshold

Written by `python -m evals.cache`. Embedder `multilingual-e5-small+f80102d3f2a1`, pairs from `evals/datasets/cache_pairs`.

- Chosen `cosine_ge`: **0.997** (never below 0.93).
- Same-need pairs that match at it: 0 of 33.
- Different-need pairs that match at it: 0 of 33.
- Highest different-need cosine: 0.9964.
- Median same-need cosine: 0.9670.

| cosine | need | kind | a | b |
|---|---|---|---|---|
| 0.9964 | different | direction | convert json to csv in python | convert csv to json in python |
| 0.9963 | different | direction | migrate from mysql to postgres | migrate from postgres to mysql |
| 0.9927 | same | hindi | पायथन कैसे सीखें | पायथन सीखने का तरीका |
| 0.9906 | same | word-order | linux commands for devops | devops linux commands |
| 0.9897 | same | paraphrase | tutorial on kubernetes networking | kubernetes networking tutorial |
| 0.9872 | same | paraphrase | prepare for system design interviews | system design interview preparation |
| 0.9859 | same | paraphrase | best way to learn react hooks | how should I learn react hooks |
| 0.9850 | same | word-order | rust ownership beginner guide | beginner guide to ownership in rust |
| 0.9843 | different | negation | react state management with redux | react state management without redux |
| 0.9792 | same | paraphrase | how to start with machine learning | getting started with machine learning |
| 0.9784 | same | paraphrase | how do sql joins work | explain how joins work in sql |
| 0.9770 | same | paraphrase | what is a binary search tree | binary search tree explained |
| 0.9757 | same | paraphrase | what is an api gateway | api gateway explained |
| 0.9748 | same | paraphrase | how to deploy a django app | steps to deploy a django application |
| 0.9735 | same | paraphrase | fix CORS error in express | how to solve the CORS error in an express server |
| 0.9726 | same | paraphrase | git rebase vs merge | difference between git merge and git rebase |
| 0.9716 | same | spelling | javascript async await | javascript async/await |
| 0.9701 | same | paraphrase | what are python generators | python generators explained |
| 0.9686 | different | negation | deploy a website with a credit card | deploy a website without a credit card |
| 0.9685 | same | spelling | how do sql joins work? | How Do SQL Joins Work |
| 0.9670 | same | filler | please can you help me understand css flexbox | understand css flexbox |
| 0.9620 | different | negation | enable CORS in express | disable CORS in express |
| 0.9611 | same | paraphrase | learn python decorators | I want to learn decorators in python |
| 0.9594 | same | hinglish | sql joins kaise kaam karte hain | sql me joins kaise work karte hai |
| 0.9555 | different | negation | how to use global variables in python | how to avoid global variables in python |
| 0.9553 | different | technology | fix CORS error in express | fix CORS error in django |
| 0.9530 | same | paraphrase | learn sql for interviews | sql interview preparation |
| 0.9514 | same | filler | I need something on oauth 2 flows | oauth 2 flows |
| 0.9489 | same | hindi | रिकर्शन क्या होता है | रिकर्शन समझाइए |
| 0.9486 | same | paraphrase | what is docker used for | why do people use docker |
| 0.9483 | same | paraphrase | how does garbage collection work in java | java garbage collector explained |
| 0.9479 | different | technology | sql joins kaise kaam karte hain | sql indexes kaise kaam karte hain |
| 0.9468 | different | technology | how does garbage collection work in java | how does garbage collection work in go |
| 0.9463 | different | concept | tutorial on kubernetes networking | tutorial on kubernetes storage |
| 0.9446 | same | paraphrase | how to index a postgres table | creating indexes in postgres |
| 0.9415 | different | version | migrate to angular 15 | migrate to angular 17 |
| 0.9411 | same | paraphrase | why is my docker container exiting immediately | docker container stops as soon as it starts |
| 0.9407 | different | technology | how to index a postgres table | how to index a mysql table |
| 0.9395 | different | action | install docker on ubuntu | uninstall docker from ubuntu |
| 0.9390 | different | technology | how to deploy a django app | how to deploy a flask app |
| 0.9373 | same | hindi | what is docker | डॉकर क्या है |
| 0.9360 | same | hindi | how do sql joins work | एसक्यूएल जॉइन कैसे काम करते हैं |
| 0.9359 | same | hinglish | python seekhna hai, kahan se shuru karu | python sikhna hai kaha se start karu |
| 0.9359 | different | version | what is new in python 2 | what is new in python 3 |
| 0.9355 | different | concept | python list comprehension | python dictionary comprehension |
| 0.9353 | different | technology | learn python decorators | learn typescript decorators |
| 0.9346 | different | goal | learn sql for interviews | learn sql for data analysis |
| 0.9341 | different | platform | install docker on ubuntu | install docker on windows |
| 0.9340 | same | hinglish | docker kya hota hai | docker kya hai samjhao |
| 0.9252 | different | concept | left join in sql | inner join in sql |
| 0.9215 | different | technology | how do sql joins work | how do mongodb joins work |
| 0.9195 | different | format | podcast about system design | book about system design |
| 0.9101 | different | level | introduction to kubernetes | kubernetes internals for experienced engineers |
| 0.9098 | different | technology | aws s3 tutorial | aws ec2 tutorial |
| 0.9049 | same | hinglish | what is recursion | recursion kya hota hai |
| 0.9045 | different | technology | पायथन कैसे सीखें | जावा कैसे सीखें |
| 0.8985 | different | level | sql for beginners | advanced sql |
| 0.8973 | different | concept | git rebase vs merge | git reset vs revert |
| 0.8947 | same | hinglish | how do sql joins work | sql joins kaise kaam karte hain |
| 0.8935 | same | hinglish | system design interview ki taiyari kaise kare | how to prepare for system design interviews |
| 0.8868 | different | goal | why is my docker container exiting immediately | why is my docker image so large |
| 0.8839 | different | level | react basics | react performance optimisation in depth |
| 0.8791 | different | technology | best way to learn react hooks | best way to learn vue composables |
| 0.8652 | different | concept | what is a binary search tree | what is a binary heap |
| 0.8573 | different | format | video course on docker | article on docker |
| 0.8545 | different | technology | learn python decorators | learn java annotations |
