"""Split B2 diagnostic. Separate width-specific caps and a fixed expanded root."""
from roots import case
if __name__ == '__main__':
    for w,g,G,C,tag in [(3,'L',360,16,'reset'),(2,'L',360,16,'reset'),
                         (1,'L',360,16,'reset'),(3,'L',1080,48,'fixed'),
                         (3,'P',360,16,'strict'),(3,'E',360,16,'strict')]:
        case('split',w,g,'B2',G,C,tag)

